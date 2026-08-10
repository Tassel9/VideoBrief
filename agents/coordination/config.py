"""Coordination feature-mode and safety configuration."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from agents.coordination.errors import CoordinationConfigurationError
from agents.coordination.types import CoordinationMode
from core.relational_db import is_mysql_backend


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise CoordinationConfigurationError(f"{name} must be an integer") from exc
    if value <= 0:
        raise CoordinationConfigurationError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class CoordinationConfig:
    mode: CoordinationMode
    canary_percent: int
    event_transport: str
    max_rounds: int
    max_replans: int
    work_item_lease_seconds: int
    max_reworks: int
    review_policy_path: str
    registry_path: str
    retention_policy_path: str
    single_host: bool

    @classmethod
    def from_env(cls) -> "CoordinationConfig":
        try:
            mode = CoordinationMode(os.getenv("EVIDENCE_BOARD_MODE", "disabled").strip().lower())
        except ValueError as exc:
            raise CoordinationConfigurationError(
                "EVIDENCE_BOARD_MODE must be disabled, shadow, canary, or enforce"
            ) from exc
        try:
            canary_percent = int(os.getenv("EVIDENCE_BOARD_CANARY_PERCENT", "0"))
        except ValueError as exc:
            raise CoordinationConfigurationError("EVIDENCE_BOARD_CANARY_PERCENT must be an integer") from exc
        if not 0 <= canary_percent <= 100:
            raise CoordinationConfigurationError("EVIDENCE_BOARD_CANARY_PERCENT must be between 0 and 100")
        if mode == CoordinationMode.CANARY and not 1 <= canary_percent <= 100:
            raise CoordinationConfigurationError("canary mode requires EVIDENCE_BOARD_CANARY_PERCENT=1..100")
        transport = os.getenv("EVIDENCE_BOARD_EVENT_TRANSPORT", "mysql_outbox").strip().lower()
        if transport not in {"mysql_outbox", "relational_outbox", "sqlite_outbox"}:
            raise CoordinationConfigurationError("event transport must be mysql_outbox or relational_outbox")
        if transport == "sqlite_outbox" and is_mysql_backend():
            transport = "mysql_outbox"
        topology = os.getenv("DOCFLOW_DEPLOYMENT_TOPOLOGY", "single_host").strip().lower()
        single_host = topology in {"single_host", "single-host", "local", "development"}
        if (
            mode in {CoordinationMode.CANARY, CoordinationMode.ENFORCE}
            and not single_host
            and not is_mysql_backend()
        ):
            raise CoordinationConfigurationError(
                "non-MySQL EvidenceBoard canary/enforce requires DOCFLOW_DEPLOYMENT_TOPOLOGY=single_host"
            )
        if mode in {CoordinationMode.CANARY, CoordinationMode.ENFORCE}:
            hitl_checkpoint = os.getenv("HITL_CHECKPOINT_ENABLED", "0").lower() in {
                "1", "true", "yes", "on"
            }
            hitl_api = os.getenv("HITL_UNIFIED_API_ENABLED", "0").lower() in {
                "1", "true", "yes", "on"
            }
            if not hitl_checkpoint or not hitl_api:
                raise CoordinationConfigurationError(
                    "EvidenceBoard canary/enforce requires HITL_CHECKPOINT_ENABLED=1 "
                    "and HITL_UNIFIED_API_ENABLED=1"
                )
        return cls(
            mode=mode,
            canary_percent=canary_percent,
            event_transport=transport,
            max_rounds=_positive_int("EVIDENCE_BOARD_MAX_ROUNDS", 12),
            max_replans=_positive_int("EVIDENCE_BOARD_MAX_REPLANS", 2),
            work_item_lease_seconds=_positive_int("EVIDENCE_BOARD_WORK_ITEM_LEASE_SECONDS", 120),
            max_reworks=_positive_int("EVIDENCE_BOARD_MAX_REWORKS", 2),
            review_policy_path=os.getenv(
                "EVIDENCE_BOARD_REVIEW_POLICY_PATH", "config/coordination/review_policies.yaml"
            ),
            registry_path=os.getenv(
                "EVIDENCE_BOARD_AGENT_REGISTRY_PATH", "config/coordination/agent_registry.yaml"
            ),
            retention_policy_path=os.getenv(
                "EVIDENCE_BOARD_RETENTION_POLICY_PATH", "config/coordination/retention.yaml"
            ),
            single_host=single_host,
        )

    def selected_for_request(self, routing_key: str) -> bool:
        if self.mode == CoordinationMode.ENFORCE:
            return True
        if self.mode != CoordinationMode.CANARY:
            return False
        bucket = int(hashlib.sha256(routing_key.encode("utf-8")).hexdigest()[:8], 16) % 100
        return bucket < self.canary_percent

def validate_coordination_configuration() -> dict[str, object]:
    config = CoordinationConfig.from_env()
    return {
        "mode": config.mode.value,
        "canary_percent": config.canary_percent,
        "event_transport": config.event_transport,
        "single_host": config.single_host,
        "hitl_checkpoint_enabled": os.getenv("HITL_CHECKPOINT_ENABLED", "0").lower()
        in {"1", "true", "yes", "on"},
        "hitl_unified_api_enabled": os.getenv("HITL_UNIFIED_API_ENABLED", "0").lower()
        in {"1", "true", "yes", "on"},
        "review_policy_path": config.review_policy_path,
        "registry_path": config.registry_path,
    }
