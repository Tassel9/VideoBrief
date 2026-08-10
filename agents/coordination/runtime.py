"""Application-level EvidenceBoard runtime and safe Shadow executor."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Mapping

from agents.coordination.artifacts import ArtifactPublisher
from agents.coordination.config import CoordinationConfig
from agents.coordination.finalizer import CoordinationFinalizer
from agents.coordination.hitl import CoordinationGateService
from agents.coordination.metrics import DURATION, RUNS
from agents.coordination.progress import ProgressLimits, RuleBasedProgressAssessor
from agents.coordination.registry import AgentRegistry
from agents.coordination.reviewer import ReviewPolicyRegistry, ReviewerAdapter, ReviewWorker
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import CoordinationMode, PrincipalScope
from agents.coordination.worker import SpecialistAgent, SpecialistWorker
from agents.coordinator_agent import CoordinatorAgent
from agents.hitl.types import RunStatus


@dataclass(frozen=True)
class CoordinationExecutionResult:
    run_id: str
    status: str
    response: str
    board: dict[str, Any]
    shadow: bool = False
    wait_reason: str = ""


class EvidenceBoardApplication:
    def __init__(
        self,
        *,
        store: CoordinationStore,
        config: CoordinationConfig,
        specialists: Mapping[str, SpecialistAgent],
        reviewers: Mapping[str, ReviewerAdapter],
    ):
        self.store = store
        self.config = config
        self.registry = AgentRegistry(config.registry_path, store=store)
        self.policies = ReviewPolicyRegistry(config.review_policy_path, store=store)
        self.publisher = ArtifactPublisher(store)
        self.specialists = dict(specialists)
        self.reviewers = dict(reviewers)
        self.gates = CoordinationGateService(store)
        self.coordinator = CoordinatorAgent(
            store,
            RuleBasedProgressAssessor(
                ProgressLimits(max_rounds=config.max_rounds, max_replans=config.max_replans)
            ),
            CoordinationFinalizer(store, self.publisher),
            max_reworks=config.max_reworks,
            gate_service=self.gates,
        )

    async def execute(
        self,
        *,
        run_id: str | None = None,
        request_id: str,
        goal: str,
        scope: PrincipalScope,
        evidence_chunks: tuple[str, ...] = (),
    ) -> CoordinationExecutionResult:
        started = time.monotonic()
        if self.config.mode == CoordinationMode.SHADOW:
            result = await self.run_shadow(
                run_id=run_id,
                request_id=request_id,
                goal=goal,
                scope=scope,
                evidence_chunks=evidence_chunks,
            )
            self._observe_result(result, started)
            return result
        board = await self.coordinator.start(
            run_id=run_id,
            scope=scope,
            request_id=request_id,
            goal=goal,
            evidence_chunks=evidence_chunks,
        )
        run_id = board["run"]["run_id"]
        result = await self.resume(run_id, scope=scope)
        self._observe_result(result, started)
        return result

    async def resume(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
    ) -> CoordinationExecutionResult:
        """Continue one durable Board after process restart or Human Gate resolution."""

        run = self.store.get_run(run_id, scope=scope)
        if run["status"] == "resuming":
            self.store.hitl.transition_run(
                run_id,
                expected_run_version=int(run["run_version"]),
                target=RunStatus.RUNNING,
                event_type="coordination_resumed",
            )
        for _ in range(self.config.max_rounds):
            current = self.store.get_board_snapshot(run_id, scope=scope)
            if current["run"]["status"] in {"succeeded", "failed", "cancelled", "waiting_human"}:
                return self._result(current)
            workers = [
                SpecialistWorker(
                    self.store,
                    self.registry,
                    self.policies,
                    self.publisher,
                    agent,
                    scope=scope,
                    run_id=run_id,
                    lease_seconds=self.config.work_item_lease_seconds,
                )
                for agent in self.specialists.values()
            ]
            worker_results = await asyncio.gather(
                *(worker.run_once() for worker in workers), return_exceptions=True
            )
            progressed = any(value is True for value in worker_results)
            review_progress = await self._dispatch_reviews(run_id)
            progressed = progressed or review_progress
            await self.coordinator.step(run_id, scope=scope)
            after = self.store.get_board_snapshot(run_id, scope=scope)
            if after["run"]["status"] in {"succeeded", "failed", "cancelled", "waiting_human"}:
                return self._result(after)
            if not progressed and after["snapshot_hash"] == current["snapshot_hash"]:
                break
        board = self.store.get_board_snapshot(run_id, scope=scope)
        return self._result(board, wait_reason="bounded coordination loop did not converge")

    async def _dispatch_reviews(self, run_id: str) -> bool:
        progressed = False
        for reviewer_id, adapter in self.reviewers.items():
            consumer_group = f"reviewer:{reviewer_id}"
            worker_id = f"review-worker:{reviewer_id}"
            deliveries = self.store.claim_deliveries(
                consumer_group=consumer_group,
                worker_id=worker_id,
                lease_seconds=30,
                run_id=run_id,
                limit=100,
            )
            worker = ReviewWorker(
                self.store,
                self.publisher,
                adapter,
                worker_id=worker_id,
            )
            for delivery in deliveries:
                await worker.handle_delivery(delivery)
                progressed = True
        return progressed

    async def run_shadow(
        self,
        *,
        run_id: str | None = None,
        request_id: str,
        goal: str,
        scope: PrincipalScope,
        evidence_chunks: tuple[str, ...] = (),
    ) -> CoordinationExecutionResult:
        """Record planning decisions only; never claim work or execute tools."""

        board = await self.coordinator.start(
            run_id=run_id,
            scope=scope,
            request_id=f"shadow:{request_id}",
            goal=goal,
            evidence_chunks=evidence_chunks,
        )
        return CoordinationExecutionResult(
            run_id=board["run"]["run_id"],
            status="shadow_planned",
            response="",
            board=board,
            shadow=True,
            wait_reason="shadow mode records route and WorkItems without claiming or side effects",
        )

    @staticmethod
    def _result(board: dict[str, Any], *, wait_reason: str = "") -> CoordinationExecutionResult:
        run = board["run"]
        result = run.get("result") or {}
        response = str(result.get("content") or "") if isinstance(result, dict) else str(result or "")
        if run["status"] == "waiting_human" and not wait_reason:
            wait_reason = "coordination requires a human decision"
        return CoordinationExecutionResult(
            run_id=run["run_id"],
            status=run["status"],
            response=response,
            board=board,
            wait_reason=wait_reason,
        )

    def _observe_result(self, result: CoordinationExecutionResult, started: float) -> None:
        RUNS.labels(mode=self.config.mode.value, status=result.status).inc()
        DURATION.labels(mode=self.config.mode.value).observe(max(time.monotonic() - started, 0.0))
