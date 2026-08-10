"""Capability snapshot construction for AgentHarness runs."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable

from agents.harness.contracts import CapabilitySnapshot


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _public_model_config(registry: Any, requested_model: str) -> Dict[str, Any]:
    if registry is None:
        return {"model_id": requested_model}
    config = None
    try:
        config = registry.get(requested_model)
    except Exception:
        config = None
    if config is None:
        try:
            config = registry.get_default()
        except Exception:
            return {"model_id": requested_model}
    return {
        "name": str(getattr(config, "name", "")),
        "model_id": str(getattr(config, "model_id", requested_model)),
        "provider": str(getattr(config, "provider", "")),
        "api_type": str(getattr(config, "api_type", "")),
        "enabled": bool(getattr(config, "enabled", True)),
    }


def _prompt_manifest(registry: Any) -> Dict[str, Any]:
    if registry is None:
        return {"enabled": False}
    manifest: Dict[str, Any] = {"enabled": True, "agents": {}}
    try:
        names: Iterable[str] = registry.list_agents()
        for name in sorted(str(item) for item in names):
            manifest["agents"][name] = sorted(
                str(version) for version in registry.list_versions(name)
            )
    except Exception:
        # A snapshot must remain available even if an optional registry cannot
        # enumerate itself.  The class identity is still stable and auditable.
        manifest["registry_type"] = type(registry).__name__
    return manifest


def _skill_manifest(paths: Any) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    for raw in sorted(str(item) for item in (paths or [])):
        path = Path(raw)
        entry: Dict[str, Any] = {"path": path.as_posix(), "exists": path.exists()}
        if path.is_file():
            try:
                entry["content_hash"] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                entry["content_hash"] = "unreadable"
        manifest.append(entry)
    return manifest


def _tool_manifest(tool_manager: Any) -> list[dict[str, Any]]:
    tools = getattr(tool_manager, "_tools", {}) if tool_manager is not None else {}
    result: list[dict[str, Any]] = []
    for name, tool in sorted(tools.items(), key=lambda item: str(item[0])):
        manifest = getattr(tool, "manifest", None)
        result.append(
            {
                "name": str(name),
                "version": str(getattr(tool, "version", "")),
                "parameters": getattr(tool, "parameters", None)
                or getattr(tool, "input_schema", None)
                or getattr(tool, "schema", None)
                or {},
                "risk_level": str(getattr(manifest, "risk_level", "")),
                "requires_approval": bool(getattr(manifest, "requires_approval", False)),
            }
        )
    return result


class CapabilitySnapshotBuilder:
    """Builds deterministic, secret-free bindings for a concrete request."""

    POLICY_ENV_NAMES = (
        "AGENT_HARNESS_MODE",
        "CRITIC_ENABLED",
        "HITL_CHECKPOINT_ENABLED",
        "HITL_UNIFIED_API_ENABLED",
        "EVIDENCE_BOARD_MODE",
        "AGENT_HARNESS_DAG_EXECUTION_MODE",
        "TOOL_PERMISSION_POLICY",
    )

    def build(self, request: Any, harness: Any) -> CapabilitySnapshot:
        requested_model = str(getattr(request, "model", "") or getattr(harness, "_model", ""))
        model_config = _public_model_config(getattr(harness, "_model_registry", None), requested_model)
        model_id = str(model_config.get("model_id") or model_config.get("name") or requested_model)
        policies = {name: os.getenv(name, "") for name in self.POLICY_ENV_NAMES}
        code_version = (
            os.getenv("DOCFLOW_GIT_SHA")
            or os.getenv("GIT_SHA")
            or os.getenv("COMMIT_SHA")
            or "workspace"
        )
        prompt_binding = {
            "registry": _prompt_manifest(getattr(harness, "_prompt_registry", None)),
            "assignments": {
                str(name): {
                    "experiment_id": str(getattr(value, "experiment_id", "")),
                    "prompt_version": str(getattr(value, "prompt_version", "")),
                    "variant": str(getattr(value, "variant", "")),
                }
                for name, value in sorted(
                    dict(getattr(request, "prompt_assignments", {}) or {}).items()
                )
            },
        }
        return CapabilitySnapshot(
            run_id=str(request.run_id),
            request_id=str(request.request_id),
            execution_id=str(request.execution_id),
            model_id=model_id,
            model_config_hash=_canonical_hash(model_config),
            prompt_registry_hash=_canonical_hash(prompt_binding),
            skill_manifest_hash=_canonical_hash(_skill_manifest(getattr(request, "skill_paths", None))),
            tool_schema_hash=_canonical_hash(_tool_manifest(getattr(harness, "_tool_manager", None))),
            policy_hash=_canonical_hash(policies),
            code_version=code_version,
            data_namespace=os.getenv("DOCFLOW_MEMORY_NAMESPACE", "harness-v1"),
        )
