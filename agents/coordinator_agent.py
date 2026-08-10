"""Dynamic EvidenceBoard coordinator; it never constructs or executes a DAG."""

from __future__ import annotations

from typing import Any

from agents.coordination.finalizer import CoordinationFinalizer
from agents.coordination.progress import RuleBasedProgressAssessor
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import (
    EvidenceRef,
    PrincipalScope,
    WorkItemStatus,
    canonical_hash,
    new_coordination_id,
)


class CoordinatorAgent:
    def __init__(
        self,
        store: CoordinationStore,
        assessor: RuleBasedProgressAssessor,
        finalizer: CoordinationFinalizer,
        *,
        coordinator_id: str = "coordinator",
        coordinator_version: str = "v1",
        policy_version: str = "progress-v1",
        lease_seconds: int = 60,
        max_reworks: int = 2,
        gate_service: Any | None = None,
    ):
        self.store = store
        self.assessor = assessor
        self.finalizer = finalizer
        self.coordinator_id = coordinator_id
        self.coordinator_version = coordinator_version
        self.policy_version = policy_version
        self.lease_seconds = max(lease_seconds, 5)
        self.max_reworks = max(max_reworks, 1)
        self.gate_service = gate_service

    async def start(
        self,
        *,
        run_id: str | None = None,
        scope: PrincipalScope,
        request_id: str,
        goal: str,
        completion_criteria: tuple[str, ...] = (),
        evidence_chunks: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        board = self.store.create_run(
            run_id=run_id,
            scope=scope,
            request_id=request_id,
            goal=goal,
            completion_criteria=completion_criteria,
            created_by=self.coordinator_id,
        )
        for index, chunk in enumerate(evidence_chunks):
            self.store.add_evidence(
                EvidenceRef(
                    evidence_id=new_coordination_id("evidence"),
                    tenant_id=scope.tenant_id,
                    user_id=scope.user_id,
                    run_id=board["run"]["run_id"],
                    source_type="request_context",
                    source_ref=f"request:{request_id}:evidence:{index}",
                    source_hash=canonical_hash({"content": chunk}),
                    locator={"index": index, "content": chunk},
                    trust_level="request_authorized",
                    data_classification="private",
                ),
                scope=scope,
            )
        await self.step(board["run"]["run_id"], scope=scope)
        return self.store.get_board_snapshot(board["run"]["run_id"], scope=scope)

    async def step(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        trigger_event_seq: int | None = None,
        delivery: dict[str, Any] | None = None,
        delivery_worker_id: str = "",
    ) -> dict[str, Any]:
        lease = self.store.claim_run(
            run_id,
            scope=scope,
            owner=self.coordinator_id,
            lease_seconds=self.lease_seconds,
        )
        for item in self.store.list_work_items(run_id, scope=scope, status=WorkItemStatus.REWORK):
            if int(item["attempt"]) + 1 < min(int(item["max_attempts"]), self.max_reworks + 1):
                self.store.requeue_rework(
                    item["work_item_id"],
                    scope=scope,
                    expected_version=int(item["version"]),
                    actor_id=self.coordinator_id,
                )
        board = self.store.get_board_snapshot(run_id, scope=scope)
        decision = self.assessor.assess(
            board,
            scope=scope,
            trigger_event_seq=trigger_event_seq,
        )
        delivery_claim = None
        if delivery is not None:
            delivery_claim = (
                delivery["event_id"],
                delivery["consumer_group"],
                int(delivery["claim_epoch"]),
                int(delivery["version"]),
                delivery_worker_id,
            )
        progress = self.store.apply_progress_decision(
            run_id,
            scope=scope,
            lease_epoch=int(lease["lease_epoch"]),
            coordinator_id=self.coordinator_id,
            coordinator_version=self.coordinator_version,
            policy_version=self.policy_version,
            decision=decision,
            delivery_claim=delivery_claim,
        )
        if decision.goal_satisfied and decision.next_action == "finalize":
            current = self.store.get_run(run_id, scope=scope)
            await self.finalizer.finalize(
                run_id,
                scope=scope,
                expected_run_version=int(current["run_version"]),
                lease_epoch=int(lease["lease_epoch"]),
                coordinator_id=self.coordinator_id,
                selected=decision.final_artifacts,
            )
        elif decision.stalled and decision.next_action == "escalate" and self.gate_service is not None:
            current_board = self.store.get_board_snapshot(run_id, scope=scope)
            pending_artifact = next(
                (
                    artifact
                    for artifact in current_board["artifacts"]
                    if artifact["review_state"] in {"pending", "escalated"}
                ),
                None,
            )
            blocked_item = next(
                (
                    item
                    for item in current_board["work_items"]
                    if item["status"] in {"blocked", "waiting_human", "rework"}
                ),
                None,
            )
            if pending_artifact is not None:
                subject_type = "artifact_revision"
                subject_id = pending_artifact["artifact_id"]
                subject_version = str(pending_artifact["version"])
            elif blocked_item is not None:
                subject_type = "work_item"
                subject_id = blocked_item["work_item_id"]
                subject_version = str(blocked_item["version"])
            else:
                subject_type = "run"
                subject_id = run_id
                subject_version = str(current_board["run"]["run_version"])
            self.gate_service.create_gate(
                run_id=run_id,
                scope=scope,
                subject_type=subject_type,
                subject_id=subject_id,
                subject_version=subject_version,
                reason_code="collaboration_stall",
                summary=decision.reason_summary,
                checkpoint_state={
                    "run_version": current_board["run"]["run_version"],
                    "ledger_version": progress["ledger_version"],
                    "event_cursor": current_board["event_cursor"],
                    "reason_summary": decision.reason_summary,
                },
            )
        return progress

    async def handle_delivery(self, delivery: dict[str, Any], *, worker_id: str) -> object:
        run = self.store.hitl.get_run(delivery["run_id"])
        scope = PrincipalScope(run["tenant_id"], run["user_id"])
        await self.step(
            delivery["run_id"],
            scope=scope,
            trigger_event_seq=int(delivery["event_seq"]),
            delivery=delivery,
            delivery_worker_id=worker_id,
        )
        from agents.coordination.event_bus import ACKED_IN_HANDLER

        return ACKED_IN_HANDLER
