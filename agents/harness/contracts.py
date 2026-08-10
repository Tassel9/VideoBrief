"""Stable public contracts for the DocFlow Agent Harness.

The contracts in this module are deliberately provider-neutral and contain
only serialisable, audit-safe values.  Raw prompts, credentials and hidden
reasoning must never be copied into a capability snapshot.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional


HARNESS_SCHEMA_VERSION = "1.0"


class HarnessRunStatus(str, Enum):
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    WAITING_HUMAN = "waiting_human"
    RESUMING = "resuming"
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class CapabilitySnapshot:
    """Immutable set of version/hash bindings used by one Agent run."""

    run_id: str
    request_id: str
    execution_id: str
    model_id: str
    model_config_hash: str
    prompt_registry_hash: str
    skill_manifest_hash: str
    tool_schema_hash: str
    policy_hash: str
    code_version: str
    data_namespace: str
    schema_version: str = HARNESS_SCHEMA_VERSION
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_safe_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HarnessInspection:
    run_id: str
    status: HarnessRunStatus
    request_id: str = ""
    execution_id: str = ""
    capability_snapshot: Optional[Dict[str, Any]] = None
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        return payload


@dataclass
class ActiveHarnessRun:
    run_id: str
    request_id: str
    execution_id: str
    cancel_event: Any
    capability_snapshot: CapabilitySnapshot
    status: HarnessRunStatus = HarnessRunStatus.RUNNING
