"""Stable domain contracts for the knowledge self-update loop."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Sequence


SCHEMA_VERSION = "knowledge-evolution-v1"
VALIDATION_POLICY_VERSION = "wiki-checker-v1"


class OutcomeStatus(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class CandidateType(str, Enum):
    PROJECT_FACT = "project_fact"
    DECISION = "decision"
    PROCEDURE = "procedure"
    FAILURE_LESSON = "failure_lesson"


class CandidateStatus(str, Enum):
    CANDIDATE = "candidate"
    QUARANTINED = "quarantined"
    VALIDATED = "validated"
    STAGED = "staged"
    REJECTED = "rejected"
    DEPRECATED = "deprecated"


class ValidationStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    QUARANTINED = "quarantined"


class WikiReleaseStatus(str, Enum):
    STAGED = "staged"
    ACTIVE = "active"
    DEPRECATED = "deprecated"


@dataclass(frozen=True)
class EvidenceRef:
    kind: str
    ref: str
    verified_level: str = "evidence_bound"
    observed_at: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExperienceEventInput:
    tenant_id: str
    user_id: str
    event_type: str
    source_type: str
    source_ref: str
    payload: Mapping[str, Any]
    evidence: Sequence[EvidenceRef]
    trace_id: str = ""
    run_id: str = ""
    task_id: str = ""
    reported_outcome: OutcomeStatus = OutcomeStatus.UNKNOWN
    idempotency_key: str = ""


@dataclass(frozen=True)
class KnowledgeCandidateDraft:
    scope_type: str
    scope_id: str
    candidate_type: CandidateType
    title: str
    content: str
    source_refs: Sequence[Mapping[str, Any]]
    evidence: Sequence[Mapping[str, Any]]
    extraction_version: str
    target_page_id: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ValidationCheck:
    name: str
    passed: bool
    hard: bool
    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationReport:
    validation_id: str
    candidate_id: str
    candidate_revision: int
    candidate_hash: str
    policy_version: str
    status: ValidationStatus
    score: float
    checks: Sequence[ValidationCheck]
    created_at: str

    @property
    def passed(self) -> bool:
        return self.status is ValidationStatus.PASSED

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["status"] = self.status.value
        return value


@dataclass(frozen=True)
class KnowledgeEvalCase:
    id: str
    query: str
    expected_ids: Sequence[str]
    tags: Sequence[str] = field(default_factory=tuple)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    normalized = re.sub(r"[^a-z0-9_]+", "_", prefix.strip().lower()).strip("_")
    return f"{normalized}_{uuid.uuid4()}"


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def normalize_text(value: Any) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"\s+", " ", text)


def slugify(value: str) -> str:
    normalized = normalize_text(value)
    ascii_slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", normalized).strip("-")
    if ascii_slug:
        return ascii_slug[:96]
    return canonical_hash(normalized)[:24]
