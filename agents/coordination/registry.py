"""Versioned Agent Registry and capability routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import yaml

from agents.coordination.errors import CoordinationConfigurationError, CoordinationNotFoundError
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import AgentRegistration, canonical_hash, to_dict


class AgentRegistry:
    def __init__(self, path: str, *, store: Optional[CoordinationStore] = None):
        self.path = Path(path)
        self.store = store
        self.version = ""
        self.snapshot_hash = ""
        self._agents: dict[str, AgentRegistration] = {}
        self.reload()

    def reload(self) -> str:
        if not self.path.exists():
            raise CoordinationConfigurationError(f"agent registry not found: {self.path}")
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict) or not isinstance(raw.get("agents"), list):
            raise CoordinationConfigurationError("agent registry must contain an agents list")
        version = str(raw.get("version") or "").strip()
        if not version:
            raise CoordinationConfigurationError("agent registry version is required")
        agents: dict[str, AgentRegistration] = {}
        for entry in raw["agents"]:
            if not isinstance(entry, dict):
                raise CoordinationConfigurationError("agent registry entries must be objects")
            registration = AgentRegistration(
                agent_id=str(entry["agent_id"]),
                version=str(entry["version"]),
                owner=str(entry.get("owner") or "docflow"),
                status=str(entry.get("status") or "disabled"),
                capabilities=tuple(str(value) for value in entry.get("capabilities", [])),
                task_classes=tuple(str(value) for value in entry.get("task_classes", [])),
                modalities=tuple(str(value) for value in entry.get("modalities", ["text"])),
                input_schema=str(entry.get("input_schema") or ""),
                output_schema=str(entry.get("output_schema") or ""),
                tools=tuple(str(value) for value in entry.get("tools", [])),
                permissions=tuple(str(value) for value in entry.get("permissions", [])),
                health=str(entry.get("health") or "unknown"),
                last_seen=str(entry.get("last_seen") or ""),
                trust_tier=str(entry.get("trust_tier") or "internal"),
                cost=dict(entry.get("cost") or {}),
                latency=dict(entry.get("latency") or {}),
                concurrency=max(int(entry.get("concurrency", 1)), 1),
                eval_scorecard=dict(entry.get("eval_scorecard") or {}),
                known_limits=tuple(str(value) for value in entry.get("known_limits", [])),
            )
            key = f"{registration.agent_id}:{registration.version}"
            if key in agents:
                raise CoordinationConfigurationError(f"duplicate agent registry entry: {key}")
            agents[key] = registration
        payload = {"version": version, "agents": [to_dict(value) for value in agents.values()]}
        self.version = version
        self.snapshot_hash = canonical_hash(payload)
        self._agents = agents
        if self.store is not None:
            stored = self.store.save_registry_snapshot(version=version, payload=payload)
            if stored != self.snapshot_hash:
                raise CoordinationConfigurationError("agent registry snapshot hash mismatch")
        return self.snapshot_hash

    def get(self, agent_id: str, version: str | None = None) -> AgentRegistration:
        if version:
            value = self._agents.get(f"{agent_id}:{version}")
        else:
            candidates = [item for item in self._agents.values() if item.agent_id == agent_id]
            value = sorted(candidates, key=lambda item: item.version, reverse=True)[0] if candidates else None
        if value is None:
            raise CoordinationNotFoundError(f"agent not found: {agent_id}:{version or 'latest'}")
        return value

    def candidates(
        self,
        capabilities: list[str] | tuple[str, ...],
        *,
        side_effect_class: str = "read_only",
    ) -> list[AgentRegistration]:
        required = set(capabilities)
        result = []
        for registration in self._agents.values():
            if registration.status != "enabled" or registration.health not in {"healthy", "unknown"}:
                continue
            if not required.issubset(set(registration.capabilities)):
                continue
            if side_effect_class != "read_only" and "write" not in registration.permissions:
                continue
            result.append(registration)
        return sorted(
            result,
            key=lambda item: (
                -float(item.eval_scorecard.get("score", 0.0)),
                float(item.cost.get("relative", 1.0)),
                item.agent_id,
                item.version,
            ),
        )

    def public_snapshot(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "snapshot_hash": self.snapshot_hash,
            "agents": [
                {
                    "agent_id": item.agent_id,
                    "version": item.version,
                    "status": item.status,
                    "capabilities": list(item.capabilities),
                    "health": item.health,
                    "known_limits": list(item.known_limits),
                }
                for item in self._agents.values()
            ],
        }
