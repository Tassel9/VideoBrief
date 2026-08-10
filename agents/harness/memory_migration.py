"""Auditable whitelist policy for importing state into the Harness namespace."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Iterable, List


class MigrationAction(str, Enum):
    MIGRATE = "migrate"
    REBUILD = "rebuild"
    REJECT = "reject"


@dataclass(frozen=True)
class MigrationDecision:
    source_id: str
    source_namespace: str
    target_namespace: str
    action: MigrationAction
    reason: str
    content_hash: str = ""


@dataclass
class MigrationManifest:
    source_namespace: str
    target_namespace: str
    schema_version: str
    approved_by: str
    decisions: List[MigrationDecision] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    signature: str = ""

    def action_counts(self) -> Dict[str, int]:
        counts = {action.value: 0 for action in MigrationAction}
        for decision in self.decisions:
            counts[decision.action.value] += 1
        return counts

    def _unsigned_payload(self) -> Dict[str, Any]:
        return {
            "source_namespace": self.source_namespace,
            "target_namespace": self.target_namespace,
            "schema_version": self.schema_version,
            "approved_by": self.approved_by,
            "decisions": [
                {**asdict(item), "action": item.action.value} for item in self.decisions
            ],
            "action_counts": self.action_counts(),
            "created_at": self.created_at,
        }

    def sign(self, signing_key: str) -> str:
        if not signing_key:
            raise ValueError("a non-empty signing key is required")
        raw = json.dumps(
            self._unsigned_payload(), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        self.signature = "hmac-sha256:" + hmac.new(
            signing_key.encode("utf-8"), raw, hashlib.sha256
        ).hexdigest()
        return self.signature

    def verify(self, signing_key: str) -> bool:
        existing = self.signature
        self.signature = ""
        try:
            expected = self.sign(signing_key)
        finally:
            self.signature = existing
        return bool(existing) and hmac.compare_digest(existing, expected)

    def to_dict(self) -> Dict[str, Any]:
        return {**self._unsigned_payload(), "signature": self.signature}


class MemoryMigrationPolicy:
    """Default-deny policy for old memories, caches, vectors and checkpoints."""

    MIGRATABLE_TYPES = frozenset(
        {"verified_fact", "user_preference", "approved_artifact", "audit_record"}
    )
    REBUILD_TYPES = frozenset({"document_vector", "derived_index"})
    REJECTED_TYPES = frozenset(
        {"scratchpad", "hidden_reasoning", "reflection", "cache", "checkpoint"}
    )

    def evaluate(
        self,
        record: Dict[str, Any],
        *,
        source_namespace: str,
        target_namespace: str,
    ) -> MigrationDecision:
        source_id = str(record.get("id") or record.get("source_id") or "")
        memory_type = str(record.get("memory_type") or record.get("type") or "").strip()
        content = record.get("content")
        content_hash = ""
        if content is not None:
            content_hash = "sha256:" + hashlib.sha256(
                json.dumps(content, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
        if memory_type in self.REBUILD_TYPES:
            return MigrationDecision(
                source_id, source_namespace, target_namespace,
                MigrationAction.REBUILD, "derived vector/index must be rebuilt from authoritative source",
                content_hash,
            )
        if memory_type in self.REJECTED_TYPES:
            return MigrationDecision(
                source_id, source_namespace, target_namespace,
                MigrationAction.REJECT, "runtime-derived or hidden state is not migratable",
                content_hash,
            )
        required = ("owner_id", "scope", "source_ref", "schema_version", "verified_at")
        missing = [name for name in required if not record.get(name)]
        if memory_type not in self.MIGRATABLE_TYPES:
            missing.insert(0, "approved memory_type")
        if str(record.get("verification_level", "")).lower() not in {"verified", "approved"}:
            missing.append("verified verification_level")
        if content is None:
            missing.append("content")
        if missing:
            return MigrationDecision(
                source_id, source_namespace, target_namespace,
                MigrationAction.REJECT,
                "missing whitelist evidence: " + ", ".join(dict.fromkeys(missing)),
                content_hash,
            )
        return MigrationDecision(
            source_id, source_namespace, target_namespace,
            MigrationAction.MIGRATE, "record satisfies provenance and verification whitelist",
            content_hash,
        )

    def build_manifest(
        self,
        records: Iterable[Dict[str, Any]],
        *,
        source_namespace: str,
        target_namespace: str,
        schema_version: str,
        approved_by: str,
    ) -> MigrationManifest:
        if not approved_by:
            raise ValueError("approved_by is required")
        return MigrationManifest(
            source_namespace=source_namespace,
            target_namespace=target_namespace,
            schema_version=schema_version,
            approved_by=approved_by,
            decisions=[
                self.evaluate(
                    record,
                    source_namespace=source_namespace,
                    target_namespace=target_namespace,
                )
                for record in records
            ],
        )
