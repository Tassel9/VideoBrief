"""Physical artifact persistence and immutable revision publication."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Sequence

from agents.coordination.errors import CoordinationError
from agents.coordination.sqlite_store import ConsumerSpec, CoordinationStore
from agents.coordination.types import (
    ArtifactDraft,
    ArtifactRevision,
    PrincipalScope,
    StorageArtifactRef,
    new_coordination_id,
)
from agents.hitl.artifact_store import HITLArtifactStore


@dataclass(frozen=True)
class PublishedArtifact:
    revision: dict[str, Any]
    content_ref: str


class ArtifactPublisher:
    """Publish content first, then atomically bind its logical revision.

    A physical blob that cannot be bound is quarantined. It can be retained for
    incident analysis and later removed by the retention job, but can never be
    reviewed or adopted.
    """

    def __init__(
        self,
        store: CoordinationStore,
        *,
        artifact_store: HITLArtifactStore | None = None,
        ttl_days: int = 30,
    ):
        self.store = store
        self.artifact_store = artifact_store or HITLArtifactStore(store.hitl)
        self.ttl_days = max(ttl_days, 1)

    def publish(
        self,
        draft: ArtifactDraft,
        *,
        scope: PrincipalScope,
        run_id: str,
        work_item_id: str,
        owner_agent_id: str,
        owner_agent_version: str,
        expected_work_item_version: int,
        lease_epoch: int,
        review_policy_version: str,
        review_policy_hash: str,
        artifact_series_id: str | None = None,
        artifact_version: int = 1,
        supersedes_artifact_id: str | None = None,
        reviewer_consumers: Sequence[ConsumerSpec] = (("reviewer", "v1", True),),
    ) -> PublishedArtifact:
        self._validate_draft(draft)
        content_ref = self.artifact_store.put_json(
            draft.content,
            tenant_id=scope.tenant_id,
            user_id=scope.user_id,
            run_id=run_id,
            artifact_type=draft.artifact_type,
            ttl_days=self.ttl_days,
        )
        storage_id = content_ref.removeprefix("artifact:")
        physical = self.store.hitl.get_artifact(storage_id, tenant_id=scope.tenant_id)
        storage = StorageArtifactRef(
            storage_artifact_id=storage_id,
            content_ref=content_ref,
            content_hash=physical["content_hash"],
            size_bytes=int(physical["size_bytes"]),
            media_type=draft.media_type,
        )
        revision = ArtifactRevision(
            artifact_id=new_coordination_id("artifact_revision"),
            artifact_series_id=artifact_series_id or new_coordination_id("artifact_series"),
            artifact_version=artifact_version,
            tenant_id=scope.tenant_id,
            user_id=scope.user_id,
            run_id=run_id,
            work_item_id=work_item_id,
            artifact_type=draft.artifact_type,
            media_type=draft.media_type,
            owner_agent_id=owner_agent_id,
            owner_agent_version=owner_agent_version,
            storage=storage,
            evidence_refs=draft.evidence_refs,
            provenance={**dict(draft.provenance), "inference_only": bool(draft.inference_only)},
            review_policy_version=review_policy_version,
            review_policy_hash=review_policy_hash,
            supersedes_artifact_id=supersedes_artifact_id,
        )
        try:
            stored = self.store.publish_artifact_revision(
                revision,
                scope=scope,
                expected_work_item_version=expected_work_item_version,
                lease_epoch=lease_epoch,
                reviewer_consumers=reviewer_consumers,
            )
        except Exception:
            with self.store.hitl.transaction() as conn:
                conn.execute(
                    "UPDATE agent_run_artifacts SET status='quarantine' WHERE artifact_id=? AND status='active'",
                    (storage_id,),
                )
            raise
        return PublishedArtifact(revision=stored, content_ref=content_ref)

    @staticmethod
    def _validate_draft(draft: ArtifactDraft) -> None:
        if not draft.artifact_type.strip() or not draft.media_type.strip():
            raise CoordinationError("artifact_type and media_type are required")
        if draft.content is None or draft.content == "":
            raise CoordinationError("artifact content cannot be empty")
        if not draft.inference_only and not draft.evidence_refs:
            raise CoordinationError("fact-bearing artifact requires EvidenceRef")
        required_provenance = {"agent_id", "agent_version"}
        if not required_provenance.issubset(draft.provenance):
            raise CoordinationError("artifact provenance must include agent_id and agent_version")
        try:
            json.dumps(draft.content, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise CoordinationError("artifact content is not JSON serializable") from exc

    def read(self, reference: str, *, scope: PrincipalScope) -> Any:
        return self.artifact_store.get_json(
            reference,
            tenant_id=scope.tenant_id,
            user_id=scope.user_id,
            is_admin=scope.is_admin,
        )
