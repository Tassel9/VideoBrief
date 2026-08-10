"""Typed collaboration gates built on the existing durable HITL subsystem."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import (
    PrincipalScope,
    ReviewDecision,
    ReviewDecisionType,
    ReviewIssue,
    canonical_hash,
    new_coordination_id,
)
from agents.hitl.checkpoint_codec import CheckpointCodec, public_payload
from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.service import HumanDecisionService
from agents.hitl.types import GateType, RunStatus, new_id


class CoordinationGateService:
    def __init__(self, store: CoordinationStore, *, codec: CheckpointCodec | None = None):
        self.store = store
        self.codec = codec or CheckpointCodec(require_encryption=True)
        self.decisions = HumanDecisionService(store.hitl, codec=self.codec)

    def create_gate(
        self,
        *,
        run_id: str,
        scope: PrincipalScope,
        subject_type: str,
        subject_id: str,
        subject_version: str,
        reason_code: str,
        summary: str,
        checkpoint_state: dict[str, Any],
        ttl_seconds: int = 86_400,
    ) -> dict[str, Any]:
        if subject_type not in {"artifact_revision", "work_item", "run"}:
            raise ValueError("unsupported collaboration gate subject")
        existing = self.store.hitl.list_gates(
            tenant_id=scope.tenant_id,
            status="pending",
            run_id=run_id,
            limit=100,
        )
        for gate in existing:
            if gate["subject_type"] == subject_type and gate["subject_id"] == subject_id:
                return gate
        run = self.store.get_run(run_id, scope=scope)
        checkpoint_version = int(run["next_checkpoint_version"])
        checkpoint_id = new_id("checkpoint")
        execution_id = f"coordination:{run_id}"
        envelope, state_hash, key_id, size = self.codec.encode(
            checkpoint_state,
            tenant_id=scope.tenant_id,
            run_id=run_id,
            object_type="checkpoint",
            object_id=checkpoint_id,
            version=checkpoint_version,
            sensitive=True,
        )
        gate_id = new_id("gate")
        gate_payload = {
            "subject_type": subject_type,
            "subject_id": subject_id,
            "subject_version": subject_version,
            "reason_code": reason_code,
        }
        resolution_codes = {
            "artifact_revision": ["accept_artifact", "request_rework", "reject_artifact"],
            "work_item": [
                "request_rework",
                "override_capability",
                "resolve_evidence_conflict",
                "cancel_collaboration",
            ],
            "run": ["resume_collaboration", "cancel_collaboration"],
        }[subject_type]
        gate_envelope, _, _, _ = self.codec.encode(
            gate_payload,
            tenant_id=scope.tenant_id,
            run_id=run_id,
            object_type="gate_payload",
            object_id=gate_id,
            version=checkpoint_version,
            sensitive=True,
        )
        _, gates = self.store.hitl.create_interruption_atomic(
            run_id=run_id,
            execution_id=execution_id,
            boundary_type="coordination_gate",
            checkpoint_id=checkpoint_id,
            checkpoint_version=checkpoint_version,
            state_json=envelope,
            state_hash=state_hash,
            encryption_key_id=key_id,
            schema_version=self.codec.schema_version,
            size_bytes=size,
            definitions={"policy_version": "coordination-gate-v1"},
            gates=[
                {
                    "gate_id": gate_id,
                    "tenant_id": scope.tenant_id,
                    "user_id": scope.user_id,
                    "gate_type": GateType.COLLABORATION_REVIEW.value,
                    "original_payload_json": gate_envelope,
                    "canonical_payload_hash": canonical_hash(gate_payload),
                    "subject_type": subject_type,
                    "subject_id": subject_id,
                    "subject_version": subject_version,
                    "subject_hash": canonical_hash(
                        {"subject_type": subject_type, "subject_id": subject_id, "version": subject_version}
                    ),
                    "public_payload": public_payload(
                        {
                            "summary": summary,
                            "reason_code": reason_code,
                            "subject_type": subject_type,
                            "subject_id": subject_id,
                            "resolution_codes": resolution_codes,
                        }
                    ),
                    "risk_snapshot": {"data_classification": "private"},
                    "reviewer_policy": {"roles": ["reviewer", "operator", "admin"]},
                    "expires_at": (
                        datetime.now(timezone.utc) + timedelta(seconds=max(ttl_seconds, 60))
                    ).isoformat(),
                }
            ],
        )
        return gates[0]

    def materialize_resolution(
        self,
        gate_id: str,
        *,
        scope: PrincipalScope,
        principal: ReviewerPrincipal,
    ) -> dict[str, Any] | None:
        """Turn a committed human decision into one fenced Board transition."""

        gate = self.store.hitl.get_gate(gate_id, tenant_id=scope.tenant_id)
        if gate["gate_type"] != GateType.COLLABORATION_REVIEW.value:
            raise ValueError("gate is not a collaboration review")
        resolution = str(gate.get("resolution_code") or "")
        if gate["subject_type"] == "artifact_revision":
            return self.materialize_artifact_resolution(
                gate_id,
                scope=scope,
                principal=principal,
            )
        run = self.store.get_run(gate["run_id"], scope=scope)
        if resolution == "cancel_collaboration":
            return self.store.cancel_run(
                gate["run_id"],
                scope=scope,
                expected_run_version=int(run["run_version"]),
                actor_id=f"human:{principal.user_id}",
            )
        if gate["subject_type"] == "work_item":
            item = self.store.get_work_item(gate["subject_id"], scope=scope)
            if str(item["version"]) != str(gate["subject_version"]):
                raise ValueError("human decision targets a stale work item version")
            if item["status"] == "rework":
                self.store.requeue_rework(
                    item["work_item_id"],
                    scope=scope,
                    expected_version=int(item["version"]),
                    actor_id=f"human:{principal.user_id}",
                    human_override=True,
                )
            elif item["status"] in {"blocked", "waiting_human"}:
                from agents.coordination.types import WorkItemStatus

                self.store.transition_work_item(
                    item["work_item_id"],
                    scope=scope,
                    expected_version=int(item["version"]),
                    target=WorkItemStatus.READY,
                    actor_id=f"human:{principal.user_id}",
                    event_type="work_item_human_resolved",
                )
        run = self.store.get_run(gate["run_id"], scope=scope)
        if run["status"] == RunStatus.RESUMING.value:
            return self.store.hitl.transition_run(
                gate["run_id"],
                expected_run_version=int(run["run_version"]),
                target=RunStatus.RUNNING,
                event_type="coordination_resumed",
            )
        return None

    def materialize_artifact_resolution(
        self,
        gate_id: str,
        *,
        scope: PrincipalScope,
        principal: ReviewerPrincipal,
    ) -> dict[str, Any]:
        gate = self.store.hitl.get_gate(gate_id, tenant_id=scope.tenant_id)
        if gate["gate_type"] != GateType.COLLABORATION_REVIEW.value:
            raise ValueError("gate is not a collaboration review")
        if gate["subject_type"] != "artifact_revision":
            raise ValueError("gate does not target an artifact revision")
        resolution = str(gate.get("resolution_code") or "")
        mapping = {
            "accept_artifact": ReviewDecisionType.ACCEPT,
            "request_rework": ReviewDecisionType.REWORK,
            "reject_artifact": ReviewDecisionType.REJECT,
        }
        if resolution not in mapping:
            raise ValueError("gate resolution cannot be materialized as an artifact review")
        artifact = self.store.get_artifact_revision(gate["subject_id"], scope=scope)
        item = self.store.get_work_item(artifact["work_item_id"], scope=scope)
        decision = ReviewDecision(
            review_id=new_coordination_id("review"),
            run_id=artifact["run_id"],
            work_item_id=artifact["work_item_id"],
            artifact_id=artifact["artifact_id"],
            artifact_version=int(artifact["artifact_version"]),
            reviewer_id="review",
            reviewer_version=f"human-v1:{principal.user_id}",
            decision_key=f"human-gate:{gate_id}:{gate['decision_id']}",
            decision=mapping[resolution],
            policy_version=artifact["review_policy_version"],
            policy_hash=artifact["review_policy_hash"],
            issues=()
            if resolution == "accept_artifact"
            else (ReviewIssue("human_review", str(gate.get("reason_text") or resolution), "high"),),
        )
        stored = self.store.save_review_decision(
            decision,
            scope=scope,
            expected_artifact_version=int(artifact["version"]),
            expected_work_item_version=int(item["version"]),
        )
        run = self.store.get_run(artifact["run_id"], scope=scope)
        if run["status"] == RunStatus.RESUMING.value:
            self.store.hitl.transition_run(
                artifact["run_id"],
                expected_run_version=int(run["run_version"]),
                target=RunStatus.RUNNING,
                event_type="coordination_resumed",
            )
        return stored
