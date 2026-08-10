"""Application service coordinating checkpoints, gates, decisions and controls."""

from __future__ import annotations

import os
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from agents.hitl.authorization import GateAuthorizationPolicy, ReviewerPrincipal
from agents.hitl.checkpoint_codec import CheckpointCodec, public_payload
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import (
    AgentInterrupted,
    AgentInterruption,
    GateStatus,
    GateType,
    GATE_POLICIES,
    HumanDecisionType,
    RunStatus,
    VersionConflictError,
    canonical_hash,
    new_id,
)


class HumanDecisionService:
    def __init__(
        self,
        store: HITLStore,
        *,
        codec: CheckpointCodec | None = None,
        authorization: GateAuthorizationPolicy | None = None,
    ):
        self.store = store
        self.codec = codec or CheckpointCodec()
        self.authorization = authorization or GateAuthorizationPolicy()

    def ensure_run(
        self,
        *,
        tenant_id: str,
        user_id: str,
        request_id: str,
        entrypoint: str,
        run_id: str | None = None,
        parent_run_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        if run_id:
            try:
                run = self.store.get_run(run_id, tenant_id=tenant_id)
                if run["status"] == RunStatus.QUEUED.value:
                    return self.store.transition_run(
                        run_id,
                        expected_run_version=run["run_version"],
                        target=RunStatus.RUNNING,
                    )
                return run
            except Exception as exc:
                from agents.hitl.types import NotFoundError

                if not isinstance(exc, NotFoundError):
                    raise
        run = self.store.create_run(
            tenant_id=tenant_id,
            user_id=user_id,
            request_id=request_id,
            entrypoint=entrypoint,
            run_id=run_id,
            parent_run_id=parent_run_id,
            task_id=task_id,
        )
        return self.store.transition_run(
            run["run_id"], expected_run_version=run["run_version"], target=RunStatus.RUNNING
        )

    def interrupt_tool_calls(
        self,
        *,
        run_id: str,
        execution_id: str,
        tenant_id: str,
        user_id: str,
        task_id: str | None,
        checkpoint_state: Mapping[str, Any],
        pending_calls: Iterable[Mapping[str, Any]],
        definitions: dict[str, str] | None = None,
        boundary_type: str = "before_action",
    ) -> AgentInterrupted:
        calls = list(pending_calls)
        if not calls:
            raise ValueError("at least one pending tool call is required")
        run = self.store.get_run(run_id, tenant_id=tenant_id)
        checkpoint_version = int(run["next_checkpoint_version"])
        checkpoint_id = new_id("checkpoint")
        envelope, state_hash, key_id, size_bytes = self.codec.encode(
            dict(checkpoint_state),
            tenant_id=tenant_id,
            run_id=run_id,
            object_type="checkpoint",
            object_id=checkpoint_id,
            version=checkpoint_version,
            sensitive=True,
        )
        gate_specs: list[dict[str, Any]] = []
        default_ttl = int(os.getenv("HITL_GATE_DEFAULT_TTL_SECONDS", "86400"))
        for call in calls:
            gate_type = GateType(call.get("gate_type", GateType.TOOL_APPROVAL.value))
            params = dict(call.get("arguments") or call.get("params") or {})
            tool_call_id = str(call.get("id") or call.get("tool_call_id") or "")
            payload_hash = canonical_hash(params)
            gate_id = new_id("gate")
            payload_envelope, _, _, _ = self.codec.encode(
                params,
                tenant_id=tenant_id,
                run_id=run_id,
                object_type="gate_payload",
                object_id=gate_id,
                version=checkpoint_version,
                sensitive=True,
            )
            ttl = min(default_ttl, GATE_POLICIES[gate_type].ttl_seconds)
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat()
            public = public_payload(
                {
                    "tool_name": str(call.get("name") or call.get("tool_name") or ""),
                    "tool_call_id": tool_call_id,
                    "risk_level": str(call.get("risk_level") or "unknown"),
                    "risk_reason": str(call.get("risk_reason") or "approval_required"),
                    "summary": str(call.get("summary") or "Tool execution requires review"),
                    "resolution_codes": list(GATE_POLICIES[gate_type].allowed_resolution_codes),
                }
            )
            supplied_policy = call.get("reviewer_policy")
            policy = dict(supplied_policy) if isinstance(supplied_policy, Mapping) else {
                "roles": list(GATE_POLICIES[gate_type].reviewer_roles),
                "separation_of_duty": False,
            }
            stages = policy.get("stages") if isinstance(policy.get("stages"), list) else []
            if stages and isinstance(stages[0], Mapping):
                policy = {**policy, **dict(stages[0]), "stages": stages}
            gate_specs.append(
                {
                    "gate_id": gate_id,
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "task_id": task_id,
                    "gate_type": gate_type.value,
                    "original_payload_json": payload_envelope,
                    "canonical_payload_hash": payload_hash,
                    "subject_type": "tool_call" if gate_type == GateType.TOOL_APPROVAL else "ledger",
                    "subject_id": tool_call_id,
                    "subject_hash": canonical_hash(
                        {
                            "tool_call_id": tool_call_id,
                            "tool_name": public.get("tool_name"),
                            "payload_hash": payload_hash,
                        }
                    ),
                    "public_payload": public,
                    "risk_snapshot": dict(call.get("risk_snapshot") or {}),
                    "reviewer_policy": policy,
                    "review_stage_count": max(1, int(call.get("review_stage_count") or len(stages) or 1)),
                    "expires_at": expires_at,
                    "tool_call_id": tool_call_id,
                    "tool_name": str(call.get("name") or call.get("tool_name") or ""),
                }
            )
        checkpoint, created_gates = self.store.create_interruption_atomic(
            run_id=run_id,
            execution_id=execution_id,
            boundary_type=boundary_type,
            checkpoint_id=checkpoint_id,
            checkpoint_version=checkpoint_version,
            state_json=envelope,
            state_hash=state_hash,
            encryption_key_id=key_id,
            schema_version=self.codec.schema_version,
            size_bytes=size_bytes,
            definitions=definitions,
            gates=gate_specs,
        )
        from agents.hitl.metrics import PENDING_GATES, observe_gate_created

        for created_gate in created_gates:
            observe_gate_created(created_gate["gate_type"])
        PENDING_GATES.set(len(self.store.list_gates(tenant_id=tenant_id, status="pending", limit=500)))
        interruptions: list[AgentInterruption] = []
        for gate in created_gates:
            interruptions.append(
                AgentInterruption(
                    gate_id=gate["gate_id"],
                    gate_type=GateType(gate["gate_type"]),
                    tool_call_id=str(gate.get("tool_call_id") or ""),
                    tool_name=gate["tool_name"],
                    checkpoint_id=checkpoint_id,
                    checkpoint_version=checkpoint["version"],
                    public_payload=gate.get("public_payload", {}),
                )
            )
        return AgentInterrupted(
            run_id=run_id,
            execution_id=execution_id,
            checkpoint_id=checkpoint_id,
            checkpoint_version=checkpoint["version"],
            interruptions=tuple(interruptions),
        )

    def reach_control_safe_point(
        self,
        *,
        run_id: str,
        tenant_id: str,
        execution_id: str,
        checkpoint_state: Mapping[str, Any],
    ) -> str | None:
        run = self.store.get_run(run_id, tenant_id=tenant_id)
        if run["status"] == RunStatus.CANCELLING.value:
            self.store.transition_run(
                run_id,
                expected_run_version=run["run_version"],
                target=RunStatus.CANCELLED,
                event_type="run_cancelled",
            )
            return RunStatus.CANCELLED.value
        if run["status"] != RunStatus.PAUSING.value:
            return None
        checkpoint_id = new_id("checkpoint")
        version = int(run["next_checkpoint_version"])
        envelope, state_hash, key_id, size_bytes = self.codec.encode(
            dict(checkpoint_state),
            tenant_id=tenant_id,
            run_id=run_id,
            object_type="checkpoint",
            object_id=checkpoint_id,
            version=version,
            sensitive=True,
        )
        self.store.create_checkpoint(
            run_id=run_id,
            execution_id=execution_id,
            boundary_type="control_safe_point",
            state_json=envelope,
            state_hash=state_hash,
            encryption_key_id=key_id,
            schema_version=self.codec.schema_version,
            size_bytes=size_bytes,
            checkpoint_id=checkpoint_id,
        )
        refreshed = self.store.get_run(run_id)
        self.store.transition_run(
            run_id,
            expected_run_version=refreshed["run_version"],
            target=RunStatus.PAUSED,
            event_type="run_paused",
        )
        return RunStatus.PAUSED.value

    def get_gate(self, gate_id: str, principal: ReviewerPrincipal) -> dict[str, Any]:
        gate = self.store.get_gate(gate_id, tenant_id=principal.tenant_id)
        self.authorization.authorize_view(principal, gate)
        return self._api_gate(gate)

    def list_gates(
        self,
        principal: ReviewerPrincipal,
        *,
        status: str | None = GateStatus.PENDING.value,
        run_id: str | None = None,
        task_id: str | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        gates = self.store.list_gates(
            tenant_id=principal.tenant_id,
            status=status,
            run_id=run_id,
            task_id=task_id,
            cursor=cursor,
            limit=limit,
        )
        return [self._api_gate(gate) for gate in gates if self.authorization.can_view(principal, gate)]

    def decide(
        self,
        gate_id: str,
        principal: ReviewerPrincipal,
        *,
        expected_checkpoint_version: int,
        decision_id: str,
        decision: HumanDecisionType,
        reason_code: str = "",
        reason_text: str = "",
        resolution_code: str = "",
        edited_payload: dict[str, Any] | None = None,
        expected_subject_version: str | None = None,
        expected_subject_hash: str | None = None,
    ) -> dict[str, Any]:
        gate = self.store.get_gate(gate_id, tenant_id=principal.tenant_id)
        self.authorization.authorize_decision(principal, gate)
        if expected_subject_version is not None and expected_subject_version != str(
            gate.get("subject_version") or ""
        ):
            raise VersionConflictError("stale subject version")
        if expected_subject_hash is not None and expected_subject_hash != gate.get("subject_hash"):
            raise VersionConflictError("stale subject hash")
        if GateType(gate["gate_type"]) in {
            GateType.KNOWLEDGE_PROMOTION,
            GateType.KNOWLEDGE_ROLLBACK,
        } and (expected_subject_version is None or expected_subject_hash is None):
            raise VersionConflictError("knowledge governance requires subject version and hash")
        reviewer_policy = gate.get("reviewer_policy") or {}
        if reviewer_policy.get("separation_of_duty") and gate.get("parent_gate_id"):
            parent = self.store.get_gate(gate["parent_gate_id"], tenant_id=principal.tenant_id)
            if parent.get("decided_by") == principal.user_id:
                from agents.hitl.types import AuthorizationError

                raise AuthorizationError("separation of duty forbids the same reviewer in consecutive stages")
        request = {
            "gate_id": gate_id,
            "expected_checkpoint_version": expected_checkpoint_version,
            "decision": decision.value,
            "reason_code": reason_code,
            "reason_text": reason_text,
            "resolution_code": resolution_code,
            "edited_payload": edited_payload,
        }
        edited_json = None
        edited_hash = None
        if edited_payload is not None:
            edited_hash = canonical_hash(edited_payload)
            edited_json, _, _, _ = self.codec.encode(
                edited_payload,
                tenant_id=gate["tenant_id"],
                run_id=gate["run_id"],
                object_type="gate_payload",
                object_id=gate_id,
                version=expected_checkpoint_version,
                sensitive=True,
            )
        decided = self.store.decide_gate(
            gate_id=gate_id,
            expected_checkpoint_version=expected_checkpoint_version,
            decision_id=decision_id,
            decision=decision,
            decision_hash=canonical_hash(request),
            decided_by=principal.user_id,
            reason_code=reason_code,
            reason_text=reason_text,
            resolution_code=resolution_code,
            edited_payload_json=edited_json,
            edited_payload_hash=edited_hash,
        )
        from agents.hitl.metrics import PENDING_GATES, observe_gate_decision

        if gate.get("decision_id") != decision_id:
            created_at = datetime.fromisoformat(decided["created_at"])
            observe_gate_decision(
                decided["gate_type"],
                decision.value,
                (datetime.now(timezone.utc) - created_at).total_seconds(),
            )
        PENDING_GATES.set(
            len(self.store.list_gates(tenant_id=principal.tenant_id, status="pending", limit=500))
        )
        if decided.get("decision_id"):
            knowledge_scope = GateType(decided["gate_type"]) in {
                GateType.KNOWLEDGE_PROMOTION,
                GateType.KNOWLEDGE_ROLLBACK,
            }
            intermediate = int(decided["review_stage"]) < int(decided["review_stage_count"])
            self.store.record_feedback(
                decision_id=decided["decision_id"],
                run_id=decided["run_id"],
                gate_id=decided["gate_id"],
                tenant_id=decided["tenant_id"],
                user_id=decided["user_id"],
                decision=decision.value,
                reason=reason_text,
                edited_payload_json=edited_json,
                decision_scope=(
                    "knowledge_governance"
                    if knowledge_scope
                    else "intermediate_review" if intermediate else "action_resolution"
                ),
                scope={"tenant_id": decided["tenant_id"], "user_id": decided["user_id"]},
                sensitivity=str(decided.get("risk_snapshot", {}).get("data_classification", "unknown")),
                experience_event_id=(
                    new_id("experience_event")
                    if os.getenv("HITL_FEEDBACK_LEARNING_ENABLED", "0").lower() in {"1", "true", "yes"}
                    else None
                ),
            )
        if not self.store.list_gates(
            tenant_id=principal.tenant_id,
            status=GateStatus.PENDING.value,
            run_id=gate["run_id"],
            limit=1,
        ):
            run = self.store.get_run(gate["run_id"], tenant_id=principal.tenant_id)
            if run["status"] == RunStatus.WAITING_HUMAN.value:
                resolved = self.store.list_gates(
                    tenant_id=principal.tenant_id,
                    status=None,
                    run_id=gate["run_id"],
                    limit=500,
                )
                target = (
                    RunStatus.CANCELLING
                    if any(item["status"] == GateStatus.CANCELLED.value for item in resolved)
                    else RunStatus.RESUMING
                )
                try:
                    self.store.transition_run(
                        run["run_id"],
                        expected_run_version=run["run_version"],
                        target=target,
                        event_type="run_resume_scheduled" if target == RunStatus.RESUMING else "run_cancel_requested",
                    )
                except VersionConflictError:
                    pass
        return self._api_gate(decided)

    def get_checkpoint_state(self, checkpoint_id: str, *, tenant_id: str, run_id: str) -> Any:
        checkpoint = self.store.get_checkpoint(checkpoint_id)
        if checkpoint["run_id"] != run_id:
            raise VersionConflictError("checkpoint/run binding mismatch")
        run = self.store.get_run(run_id, tenant_id=tenant_id)
        return self.codec.decode(
            checkpoint["state_json"],
            expected_hash=checkpoint["state_hash"],
            tenant_id=run["tenant_id"],
            run_id=run_id,
            object_type="checkpoint",
            object_id=checkpoint_id,
            version=checkpoint["version"],
        )

    def revoke(
        self,
        gate_id: str,
        principal: ReviewerPrincipal,
        *,
        revocation_id: str,
        expected_checkpoint_version: int,
        reason_code: str,
        reason_text: str = "",
    ) -> dict[str, Any]:
        if "admin" not in principal.roles and "system" not in principal.roles:
            from agents.hitl.types import AuthorizationError

            raise AuthorizationError("admin or system role is required to revoke a gate")
        self.store.get_gate(gate_id, tenant_id=principal.tenant_id)
        revoked = self.store.revoke_gate(
            gate_id=gate_id,
            tenant_id=principal.tenant_id,
            revocation_id=revocation_id,
            expected_checkpoint_version=expected_checkpoint_version,
            revoked_by=principal.user_id,
            reason_code=reason_code,
            reason_text=reason_text,
        )
        return self._api_gate(revoked)

    def get_gate_payload(self, gate: dict[str, Any]) -> dict[str, Any]:
        envelope = gate.get("edited_payload_json") or gate.get("original_payload_json")
        if not envelope:
            raise VersionConflictError("gate payload is unavailable")
        payload = self.codec.decode(
            envelope,
            expected_hash="",
            tenant_id=gate["tenant_id"],
            run_id=gate["run_id"],
            object_type="gate_payload",
            object_id=gate["gate_id"],
            version=gate["checkpoint_version"],
        )
        if canonical_hash(payload) != gate["canonical_payload_hash"]:
            from agents.hitl.checkpoint_codec import CheckpointIntegrityError

            raise CheckpointIntegrityError("gate payload hash mismatch")
        return payload

    @staticmethod
    def _api_gate(gate: dict[str, Any]) -> dict[str, Any]:
        policy = GATE_POLICIES[GateType(gate["gate_type"])]
        return {
            "gate_id": gate["gate_id"],
            "run_id": gate["run_id"],
            "execution_id": gate["execution_id"],
            "task_id": gate.get("task_id"),
            "gate_type": gate["gate_type"],
            "status": gate["status"],
            "checkpoint_version": gate["checkpoint_version"],
            "tool_call_id": gate.get("tool_call_id"),
            "tool_name": gate.get("tool_name"),
            "public_payload": gate.get("public_payload", {}),
            "risk_snapshot": gate.get("risk_snapshot", {}),
            "allowed_decisions": [decision.value for decision in policy.allowed_decisions],
            "allowed_resolution_codes": list(policy.allowed_resolution_codes),
            "reviewer_policy": {
                "roles": list((gate.get("reviewer_policy") or {}).get("roles", ())),
                "separation_of_duty": bool(
                    (gate.get("reviewer_policy") or {}).get("separation_of_duty", False)
                ),
            },
            "review_stage": gate["review_stage"],
            "review_stage_count": gate["review_stage_count"],
            "decision_id": gate.get("decision_id"),
            "decision_type": gate.get("decision_type"),
            "resolution_code": gate.get("resolution_code"),
            "reason_code": gate.get("reason_code"),
            "reason_text": gate.get("reason_text"),
            "decided_by": gate.get("decided_by"),
            "decided_at": gate.get("decided_at"),
            "expires_at": gate["expires_at"],
            "created_at": gate["created_at"],
            "updated_at": gate["updated_at"],
        }
