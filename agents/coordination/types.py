"""Stable EvidenceBoard domain contracts.

The domain module intentionally has no dependency on an agent framework, an LLM
provider, FastAPI, or a database implementation.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Optional

SCHEMA_VERSION = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_coordination_id(kind: str) -> str:
    normalized = kind.strip().lower().replace("-", "_")
    allowed = {
        "work_item",
        "artifact_revision",
        "artifact_series",
        "evidence",
        "review",
        "progress",
    }
    if normalized not in allowed:
        raise ValueError(f"unsupported coordination id kind: {kind}")
    return f"{normalized}_{uuid.uuid4()}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class WorkItemStatus(str, Enum):
    PROPOSED = "proposed"
    READY = "ready"
    CLAIMED = "claimed"
    RUNNING = "running"
    SUBMITTED = "submitted"
    REVIEWING = "reviewing"
    REWORK = "rework"
    BLOCKED = "blocked"
    WAITING_HUMAN = "waiting_human"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ArtifactRevisionState(str, Enum):
    PUBLISHED = "published"
    SUPERSEDED = "superseded"
    WITHDRAWN = "withdrawn"


class ArtifactReviewState(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REWORK_REQUESTED = "rework_requested"
    REJECTED = "rejected"
    ESCALATED = "escalated"


class ArtifactAdoptionState(str, Enum):
    PENDING = "pending"
    ADOPTED = "adopted"
    NOT_ADOPTED = "not_adopted"


class ReviewDecisionType(str, Enum):
    ACCEPT = "accept"
    REWORK = "rework"
    ESCALATE = "escalate"
    REJECT = "reject"
    ABSTAIN = "abstain"


class EventDeliveryStatus(str, Enum):
    PENDING = "pending"
    CLAIMED = "claimed"
    PROCESSED = "processed"
    DEAD_LETTER = "dead_letter"


class SideEffectClass(str, Enum):
    READ_ONLY = "read_only"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    UNKNOWN = "unknown"


class CoordinationMode(str, Enum):
    DISABLED = "disabled"
    SHADOW = "shadow"
    CANARY = "canary"
    ENFORCE = "enforce"


@dataclass(frozen=True)
class PrincipalScope:
    tenant_id: str
    user_id: str
    session_id: str = ""
    workspace_id: str = ""
    is_admin: bool = False


@dataclass(frozen=True)
class ArtifactInput:
    artifact_id: str
    artifact_version: int


@dataclass(frozen=True)
class RunGoal:
    run_id: str
    goal_version: int
    goal: str
    non_goals: tuple[str, ...] = ()
    constraints: Mapping[str, Any] = field(default_factory=dict)
    completion_criteria: tuple[str, ...] = ()
    risk_level: str = "normal"
    data_classification: str = "private"
    budget: Mapping[str, Any] = field(default_factory=dict)
    deadline_at: Optional[str] = None
    source_request_id: str = ""
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class WorkItem:
    work_item_id: str
    run_id: str
    tenant_id: str
    user_id: str
    goal_version: int
    creation_key: str
    goal: str
    acceptance_criteria: tuple[str, ...]
    required_capabilities: tuple[str, ...]
    required_artifacts: tuple[ArtifactInput, ...] = ()
    required_evidence_refs: tuple[str, ...] = ()
    non_goals: tuple[str, ...] = ()
    output_schema_ref: str = ""
    side_effect_class: SideEffectClass = SideEffectClass.READ_ONLY
    budget: Mapping[str, Any] = field(default_factory=dict)
    deadline_at: Optional[str] = None
    status: WorkItemStatus = WorkItemStatus.PROPOSED
    wait_reason: str = ""
    priority: int = 50
    session_id: str = ""
    workspace_id: str = ""
    parent_work_item_id: Optional[str] = None
    owner_agent_id: Optional[str] = None
    owner_agent_version: Optional[str] = None
    routing_policy_version: str = ""
    registry_snapshot_hash: str = ""
    lease_epoch: int = 0
    lease_expires_at: Optional[str] = None
    heartbeat_at: Optional[str] = None
    attempt: int = 0
    max_attempts: int = 2
    version: int = 1
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class ClaimLease:
    work_item_id: str
    owner_agent_id: str
    owner_agent_version: str
    lease_epoch: int
    lease_expires_at: str
    routing_policy_version: str
    registry_snapshot_hash: str


@dataclass(frozen=True)
class ClaimDecline:
    work_item_id: str
    agent_id: str
    agent_version: str
    reason_code: str
    reason_text: str = ""
    decision_key: str = ""
    created_at: str = field(default_factory=utc_now)


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    tenant_id: str
    user_id: str
    run_id: str
    source_type: str
    source_ref: str
    source_hash: str
    locator: Mapping[str, Any]
    trust_level: str
    data_classification: str
    captured_at: str = field(default_factory=utc_now)
    expires_at: Optional[str] = None
    retrieval_trace_id: str = ""
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class StorageArtifactRef:
    storage_artifact_id: str
    content_ref: str
    content_hash: str
    size_bytes: int
    media_type: str


@dataclass(frozen=True)
class ArtifactRevision:
    artifact_id: str
    artifact_series_id: str
    artifact_version: int
    tenant_id: str
    user_id: str
    run_id: str
    work_item_id: str
    artifact_type: str
    media_type: str
    owner_agent_id: str
    owner_agent_version: str
    storage: StorageArtifactRef
    evidence_refs: tuple[str, ...]
    provenance: Mapping[str, Any]
    review_policy_version: str
    review_policy_hash: str
    revision_state: ArtifactRevisionState = ArtifactRevisionState.PUBLISHED
    review_state: ArtifactReviewState = ArtifactReviewState.PENDING
    adoption_state: ArtifactAdoptionState = ArtifactAdoptionState.PENDING
    supersedes_artifact_id: Optional[str] = None
    version: int = 1
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class ReviewIssue:
    dimension: str
    detail: str
    severity: str


@dataclass(frozen=True)
class ReviewDecision:
    review_id: str
    run_id: str
    work_item_id: str
    artifact_id: str
    artifact_version: int
    reviewer_id: str
    reviewer_version: str
    decision_key: str
    decision: ReviewDecisionType
    policy_version: str
    policy_hash: str
    issues: tuple[ReviewIssue, ...] = ()
    required_changes: tuple[str, ...] = ()
    evidence_coverage: float = 0.0
    created_at: str = field(default_factory=utc_now)
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class CoordinationEvent:
    event_id: str
    event_key: str
    run_id: str
    event_seq: int
    event_type: str
    actor_id: str
    aggregate_type: str
    aggregate_id: str
    aggregate_version: int
    payload: Mapping[str, Any]
    public_payload: Mapping[str, Any]
    created_at: str


@dataclass(frozen=True)
class ProgressDecision:
    decision_key: str
    expected_run_version: int
    expected_ledger_version: int
    trigger_event_seq: Optional[int]
    goal_satisfied: bool
    forward_progress: bool
    stalled: bool
    unresolved_questions: tuple[str, ...] = ()
    new_work_items: tuple[WorkItem, ...] = ()
    cancel_work_item_ids: tuple[str, ...] = ()
    final_artifacts: tuple[ArtifactInput, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    next_action: str = "wait"
    reason_summary: str = ""
    schema_version: int = SCHEMA_VERSION


@dataclass(frozen=True)
class ProgressLedger:
    run_id: str
    ledger_version: int
    goal_version: int
    trigger_event_seq: Optional[int]
    decision_key: str
    coordinator_id: str
    coordinator_version: str
    policy_version: str
    progress: Mapping[str, Any]
    progress_hash: str
    created_at: str


@dataclass(frozen=True)
class WorkPacket:
    scope: PrincipalScope
    goal: RunGoal
    work_item: WorkItem
    artifacts: tuple[ArtifactRevision, ...] = ()
    artifact_contents: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[EvidenceRef, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    permission_snapshot: Mapping[str, Any] = field(default_factory=dict)
    trace_context: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ArtifactDraft:
    artifact_type: str
    media_type: str
    content: Any
    evidence_refs: tuple[str, ...] = ()
    provenance: Mapping[str, Any] = field(default_factory=dict)
    inference_only: bool = False


@dataclass(frozen=True)
class AgentRegistration:
    agent_id: str
    version: str
    owner: str
    status: str
    capabilities: tuple[str, ...]
    task_classes: tuple[str, ...] = ()
    modalities: tuple[str, ...] = ("text",)
    input_schema: str = ""
    output_schema: str = ""
    tools: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    health: str = "unknown"
    last_seen: str = ""
    trust_tier: str = "internal"
    cost: Mapping[str, Any] = field(default_factory=dict)
    latency: Mapping[str, Any] = field(default_factory=dict)
    concurrency: int = 1
    eval_scorecard: Mapping[str, Any] = field(default_factory=dict)
    known_limits: tuple[str, ...] = ()


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    return value


def to_dict(value: Any) -> dict[str, Any]:
    result = _jsonable(value)
    if not isinstance(result, dict):
        raise TypeError("coordination contract must serialize to an object")
    return result
