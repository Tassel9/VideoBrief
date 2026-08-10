"""Stable HITL domain contracts and state machines."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Optional


class HITLError(RuntimeError):
    """Base class for structured HITL failures."""

    code = "HITL_ERROR"


class InvalidTransitionError(HITLError):
    code = "INVALID_STATE_TRANSITION"


class VersionConflictError(HITLError):
    code = "VERSION_CONFLICT"


class DecisionConflictError(HITLError):
    code = "DECISION_CONFLICT"


class AuthorizationError(HITLError):
    code = "HITL_FORBIDDEN"


class NotFoundError(HITLError):
    code = "HITL_NOT_FOUND"


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    PAUSING = "pausing"
    PAUSED = "paused"
    RESUMING = "resuming"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class GateStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    MODIFIED = "modified"
    REPLAN_REQUESTED = "replan_requested"
    EXPIRED = "expired"
    REVOKED = "revoked"
    CANCELLED = "cancelled"


class GateType(str, Enum):
    TOOL_APPROVAL = "tool_approval"
    RECOVERY_CONFIRMATION = "recovery_confirmation"
    CREDENTIAL_REAUTH = "credential_reauth"
    KNOWLEDGE_PROMOTION = "knowledge_promotion"
    KNOWLEDGE_ROLLBACK = "knowledge_rollback"
    COLLABORATION_REVIEW = "collaboration_review"


class HumanDecisionType(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    MODIFY = "modify"
    REPLAN = "replan"
    CANCEL = "cancel"


class RiskAction(str, Enum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


class LedgerStatus(str, Enum):
    PREPARED = "prepared"
    EXECUTING = "executing"
    COMMITTED = "committed"
    FAILED = "failed"
    UNKNOWN = "unknown"


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
)
TERMINAL_GATE_STATUSES = frozenset(status for status in GateStatus if status != GateStatus.PENDING)

RUN_TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.WAITING_HUMAN,
            RunStatus.PAUSING,
            RunStatus.CANCELLING,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
        }
    ),
    RunStatus.WAITING_HUMAN: frozenset(
        {RunStatus.RESUMING, RunStatus.CANCELLING, RunStatus.FAILED}
    ),
    RunStatus.PAUSING: frozenset({RunStatus.PAUSED, RunStatus.CANCELLING, RunStatus.FAILED}),
    RunStatus.PAUSED: frozenset({RunStatus.RESUMING, RunStatus.CANCELLING}),
    RunStatus.RESUMING: frozenset(
        {RunStatus.RUNNING, RunStatus.WAITING_HUMAN, RunStatus.CANCELLING, RunStatus.FAILED}
    ),
    RunStatus.CANCELLING: frozenset({RunStatus.CANCELLED, RunStatus.FAILED}),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


DECISION_TO_GATE_STATUS: Mapping[HumanDecisionType, GateStatus] = {
    HumanDecisionType.APPROVE: GateStatus.APPROVED,
    HumanDecisionType.REJECT: GateStatus.REJECTED,
    HumanDecisionType.MODIFY: GateStatus.MODIFIED,
    HumanDecisionType.REPLAN: GateStatus.REPLAN_REQUESTED,
    HumanDecisionType.CANCEL: GateStatus.CANCELLED,
}


@dataclass(frozen=True)
class GatePolicy:
    ttl_seconds: int
    reviewer_roles: tuple[str, ...]
    allowed_decisions: tuple[HumanDecisionType, ...]
    allowed_resolution_codes: tuple[str, ...] = ()


GATE_POLICIES: Mapping[GateType, GatePolicy] = {
    GateType.TOOL_APPROVAL: GatePolicy(
        ttl_seconds=86_400,
        reviewer_roles=("reviewer", "admin"),
        allowed_decisions=(
            HumanDecisionType.APPROVE,
            HumanDecisionType.REJECT,
            HumanDecisionType.MODIFY,
            HumanDecisionType.REPLAN,
            HumanDecisionType.CANCEL,
        ),
    ),
    GateType.RECOVERY_CONFIRMATION: GatePolicy(
        ttl_seconds=86_400,
        reviewer_roles=("operator", "admin"),
        allowed_decisions=(HumanDecisionType.APPROVE, HumanDecisionType.CANCEL),
        allowed_resolution_codes=(
            "confirm_not_executed_and_retry",
            "confirm_executed_and_skip",
            "cancel_and_investigate",
        ),
    ),
    GateType.CREDENTIAL_REAUTH: GatePolicy(
        ttl_seconds=3_600,
        reviewer_roles=("owner", "admin"),
        allowed_decisions=(HumanDecisionType.APPROVE, HumanDecisionType.CANCEL),
    ),
    GateType.KNOWLEDGE_PROMOTION: GatePolicy(
        ttl_seconds=604_800,
        reviewer_roles=("knowledge_reviewer", "admin"),
        allowed_decisions=(
            HumanDecisionType.APPROVE,
            HumanDecisionType.REJECT,
            HumanDecisionType.MODIFY,
            HumanDecisionType.CANCEL,
        ),
        allowed_resolution_codes=(
            "approve_candidate",
            "reject_candidate",
            "modify_candidate",
            "promote_scope",
        ),
    ),
    GateType.KNOWLEDGE_ROLLBACK: GatePolicy(
        ttl_seconds=604_800,
        reviewer_roles=("knowledge_reviewer", "admin"),
        allowed_decisions=(HumanDecisionType.APPROVE, HumanDecisionType.CANCEL),
        allowed_resolution_codes=("deprecate_artifact", "rollback_version"),
    ),
    GateType.COLLABORATION_REVIEW: GatePolicy(
        ttl_seconds=86_400,
        reviewer_roles=("reviewer", "operator", "admin"),
        allowed_decisions=(
            HumanDecisionType.APPROVE,
            HumanDecisionType.REJECT,
            HumanDecisionType.MODIFY,
            HumanDecisionType.REPLAN,
            HumanDecisionType.CANCEL,
        ),
        allowed_resolution_codes=(
            "accept_artifact",
            "request_rework",
            "reject_artifact",
            "override_capability",
            "resolve_evidence_conflict",
            "resume_collaboration",
            "cancel_collaboration",
        ),
    ),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(kind: str) -> str:
    normalized = kind.strip().lower().replace("-", "_")
    if normalized not in {
        "run",
        "execution",
        "gate",
        "decision",
        "checkpoint",
        "ledger",
        "event",
        "artifact",
        "feedback_event",
        "experience_event",
        "trace",
        "grant",
        "control",
        "revocation",
    }:
        raise ValueError(f"unsupported HITL id kind: {kind}")
    return f"{normalized}_{uuid.uuid4()}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def validate_run_transition(current: RunStatus | str, target: RunStatus | str) -> None:
    current_status = RunStatus(current)
    target_status = RunStatus(target)
    if target_status not in RUN_TRANSITIONS[current_status]:
        raise InvalidTransitionError(f"run cannot transition {current_status.value} -> {target_status.value}")


def gate_status_for_decision(
    gate_type: GateType | str,
    decision: HumanDecisionType | str,
    *,
    resolution_code: str = "",
) -> GateStatus:
    typed_gate = GateType(gate_type)
    typed_decision = HumanDecisionType(decision)
    policy = GATE_POLICIES[typed_gate]
    if typed_decision not in policy.allowed_decisions:
        raise InvalidTransitionError(
            f"decision {typed_decision.value} is not allowed for {typed_gate.value}"
        )
    if resolution_code and policy.allowed_resolution_codes and resolution_code not in policy.allowed_resolution_codes:
        raise InvalidTransitionError(
            f"resolution {resolution_code} is not allowed for {typed_gate.value}"
        )
    if typed_gate == GateType.RECOVERY_CONFIRMATION and not resolution_code:
        raise InvalidTransitionError("recovery confirmation requires resolution_code")
    if typed_gate == GateType.RECOVERY_CONFIRMATION:
        retry_or_skip = {"confirm_not_executed_and_retry", "confirm_executed_and_skip"}
        if typed_decision == HumanDecisionType.APPROVE and resolution_code not in retry_or_skip:
            raise InvalidTransitionError("approve requires retry or skip recovery resolution")
        if typed_decision == HumanDecisionType.CANCEL and resolution_code != "cancel_and_investigate":
            raise InvalidTransitionError("cancel requires cancel_and_investigate resolution")
    if typed_gate == GateType.COLLABORATION_REVIEW:
        allowed_by_decision = {
            HumanDecisionType.APPROVE: {
                "accept_artifact",
                "override_capability",
                "resolve_evidence_conflict",
                "resume_collaboration",
            },
            HumanDecisionType.MODIFY: {"request_rework"},
            HumanDecisionType.REPLAN: {"request_rework", "resume_collaboration"},
            HumanDecisionType.REJECT: {"reject_artifact"},
            HumanDecisionType.CANCEL: {"cancel_collaboration"},
        }
        if not resolution_code or resolution_code not in allowed_by_decision[typed_decision]:
            raise InvalidTransitionError(
                f"{typed_decision.value} is incompatible with collaboration resolution {resolution_code!r}"
            )
    return DECISION_TO_GATE_STATUS[typed_decision]


@dataclass(frozen=True)
class RiskSnapshot:
    action: RiskAction
    score: float
    rule_id: str
    policy_version: str
    policy_hash: str
    breakdown: dict[str, float] = field(default_factory=dict)
    mode: str = "shadow"
    reason_code: str = ""


@dataclass(frozen=True)
class AgentInterruption:
    gate_id: str
    gate_type: GateType
    tool_call_id: str
    tool_name: str
    checkpoint_id: str
    checkpoint_version: int
    public_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentInterrupted:
    run_id: str
    execution_id: str
    checkpoint_id: str
    checkpoint_version: int
    interruptions: tuple[AgentInterruption, ...]
    status: RunStatus = RunStatus.WAITING_HUMAN

    @property
    def gate_ids(self) -> list[str]:
        return [item.gate_id for item in self.interruptions]


@dataclass(frozen=True)
class AgentRunResult:
    run_id: str
    status: RunStatus
    run_version: int
    result: Any = None
    error: Optional[str] = None
    interrupted: Optional[AgentInterrupted] = None


@dataclass(frozen=True)
class ResumePatch:
    gate_id: str
    checkpoint_version: int
    patch: dict[str, Any]
    patch_hash: str

    @classmethod
    def create(cls, gate_id: str, checkpoint_version: int, patch: dict[str, Any]) -> "ResumePatch":
        return cls(gate_id, checkpoint_version, patch, canonical_hash(patch))


@dataclass(frozen=True)
class RunEvent:
    event_id: str
    run_id: str
    event_seq: int
    event_type: str
    public_payload: dict[str, Any]
    created_at: str
    gate_id: Optional[str] = None
    execution_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
