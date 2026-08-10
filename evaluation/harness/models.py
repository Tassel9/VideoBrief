"""Serializable contracts used by the Change Validation Harness."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class GateDecision(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


@dataclass(frozen=True)
class ChangeSet:
    files: Tuple[str, ...]
    base_ref: str = ""
    head_ref: str = ""
    source: str = "explicit"

    @classmethod
    def from_files(
        cls,
        files: List[str],
        *,
        base_ref: str = "",
        head_ref: str = "",
        source: str = "explicit",
    ) -> "ChangeSet":
        clean = tuple(sorted({str(path).replace("\\", "/").lstrip("./") for path in files if path}))
        return cls(clean, base_ref=base_ref, head_ref=head_ref, source=source)


@dataclass(frozen=True)
class EvalDescriptor:
    eval_id: str
    version: str
    owner: str
    capabilities: Tuple[str, ...]
    command: Tuple[str, ...]
    timeout_seconds: int
    dataset_hash: str
    scorer_version: str
    required: bool = True
    gates: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EvalSelection:
    eval_id: str
    required: bool
    reasons: Tuple[str, ...]


@dataclass(frozen=True)
class EvalPlan:
    changes: ChangeSet
    selections: Tuple[EvalSelection, ...]
    unknown_high_risk_files: Tuple[str, ...] = ()
    integrity_sensitive: bool = False

    @property
    def eval_ids(self) -> Tuple[str, ...]:
        return tuple(item.eval_id for item in self.selections)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "changes": asdict(self.changes),
            "selections": [asdict(item) for item in self.selections],
            "unknown_high_risk_files": list(self.unknown_high_risk_files),
            "integrity_sensitive": self.integrity_sensitive,
        }

@dataclass(frozen=True)
class EvalExecutionResult:
    eval_id: str
    success: bool
    sample_count: int
    metrics: Dict[str, float] = field(default_factory=dict)
    infrastructure_error: str = ""
    exit_code: Optional[int] = None
    artifact_ref: str = ""
    stdout_tail: str = ""


@dataclass
class ValidationReport:
    plan: EvalPlan
    baseline: Dict[str, EvalExecutionResult]
    candidate: Dict[str, EvalExecutionResult]
    decision: GateDecision
    reasons: List[str]
    integrity_verified: bool
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan": self.plan.to_dict(),
            "baseline": {key: asdict(value) for key, value in self.baseline.items()},
            "candidate": {key: asdict(value) for key, value in self.candidate.items()},
            "decision": self.decision.value,
            "reasons": list(self.reasons),
            "integrity_verified": self.integrity_verified,
            "created_at": self.created_at,
        }
