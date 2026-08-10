"""Shared long-term-memory lifecycle rules.

Policy code decides transitions. Storage adapters only persist the metadata
returned by this module or physically delete IDs already selected by policy.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Mapping, Optional


class MemoryStatus:
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    DEPRECATED = "deprecated"
    SOFT_DELETED = "soft_deleted"


def is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def iso_now() -> str:
    return datetime.now().isoformat()


def is_protected(metadata: Mapping[str, Any], *, importance_threshold: float = 0.8) -> bool:
    try:
        importance = float(metadata.get("importance", 0.5) or 0.5)
    except (TypeError, ValueError):
        importance = 0.5
    return any((
        importance >= importance_threshold,
        is_truthy(metadata.get("manual_confirmed")),
        is_truthy(metadata.get("legal_hold")),
        str(metadata.get("verified_level") or "") == "human_verified",
    ))


def is_active(
    metadata: Mapping[str, Any],
    *,
    now: Optional[str] = None,
    importance_threshold: float = 0.8,
) -> bool:
    """Return whether a memory may participate in retrieval.

    Missing lifecycle fields are treated as legacy ACTIVE data. Protected
    records stay active when their original TTL elapses; maintenance extends
    their effective lifetime by refusing the eviction transition.
    """

    if is_truthy(metadata.get("is_deleted")) or is_truthy(metadata.get("is_deprecated")):
        return False
    if str(metadata.get("evicted_at") or "").strip():
        return False
    status = str(metadata.get("status") or MemoryStatus.ACTIVE).strip().lower()
    if status != MemoryStatus.ACTIVE:
        return False
    current = now or iso_now()
    valid_to = str(metadata.get("valid_to") or "").strip()
    if valid_to and valid_to <= current:
        return False
    expires_at = str(metadata.get("expires_at") or "").strip()
    if expires_at and expires_at <= current and not is_protected(
        metadata, importance_threshold=importance_threshold
    ):
        return False
    return True


def should_evict(
    metadata: Mapping[str, Any],
    *,
    now: Optional[str] = None,
    importance_threshold: float = 0.8,
) -> bool:
    current = now or iso_now()
    if is_truthy(metadata.get("is_deleted")) or is_truthy(metadata.get("is_deprecated")):
        return False
    if str(metadata.get("evicted_at") or "").strip():
        return False
    status = str(metadata.get("status") or MemoryStatus.ACTIVE).strip().lower()
    if status != MemoryStatus.ACTIVE:
        return False
    if is_protected(metadata, importance_threshold=importance_threshold):
        return False
    expires_at = str(metadata.get("expires_at") or "").strip()
    return bool(expires_at and expires_at <= current)


def soft_evict_metadata(*, reason: str, now: Optional[str] = None) -> Dict[str, Any]:
    current = now or iso_now()
    return {
        "status": MemoryStatus.SOFT_DELETED,
        "evicted_at": current,
        "eviction_reason": str(reason or "policy"),
        "updated_at": current,
    }


def superseded_metadata(
    *, superseded_by: str, reason: str = "superseded", now: Optional[str] = None
) -> Dict[str, Any]:
    current = now or iso_now()
    return {
        "status": MemoryStatus.SUPERSEDED,
        "is_deprecated": "true",
        "deprecated_reason": reason,
        "deprecated_at": current,
        "superseded_by": str(superseded_by or ""),
        "valid_to": current,
        "updated_at": current,
    }
