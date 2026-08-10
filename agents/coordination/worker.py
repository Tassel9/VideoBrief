"""Pull/claim Specialist worker with leases, bounded retries and isolation."""

from __future__ import annotations

import asyncio
import random
from contextlib import suppress
from typing import Protocol

from agents.coordination.artifacts import ArtifactPublisher, PublishedArtifact
from agents.coordination.authorization import require_tools_allowed, validate_agent_for_work_item
from agents.coordination.errors import CoordinationAuthorizationError, CoordinationVersionConflictError
from agents.coordination.metrics import CLAIM_CONFLICTS, WORK_ITEMS
from agents.coordination.registry import AgentRegistry
from agents.coordination.reviewer import ReviewPolicyRegistry
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import (
    ArtifactAdoptionState,
    ArtifactInput,
    ArtifactRevision,
    ArtifactRevisionState,
    ArtifactReviewState,
    ClaimDecline,
    EvidenceRef,
    PrincipalScope,
    RunGoal,
    SideEffectClass,
    StorageArtifactRef,
    WorkItem,
    WorkItemStatus,
    WorkPacket,
)


class SpecialistAgent(Protocol):
    agent_id: str
    agent_version: str
    capabilities: frozenset[str] | set[str]

    async def execute(self, packet: WorkPacket): ...


class SpecialistWorker:
    def __init__(
        self,
        store: CoordinationStore,
        registry: AgentRegistry,
        policies: ReviewPolicyRegistry,
        publisher: ArtifactPublisher,
        agent: SpecialistAgent,
        *,
        scope: PrincipalScope,
        run_id: str | None = None,
        lease_seconds: int = 120,
        poll_seconds: float = 1.0,
        routing_policy_version: str = "capability-v1",
        review_profile: str = "default",
    ):
        self.store = store
        self.registry = registry
        self.policies = policies
        self.publisher = publisher
        self.agent = agent
        self.scope = scope
        self.run_id = run_id
        self.lease_seconds = max(lease_seconds, 3)
        self.poll_seconds = max(poll_seconds, 0.05)
        self.routing_policy_version = routing_policy_version
        self.review_profile = review_profile
        self._stopping = False
        self._wakeup = asyncio.Event()

    def notify(self) -> None:
        self._wakeup.set()

    async def run(self) -> None:
        self._stopping = False
        backoff = self.poll_seconds
        while not self._stopping:
            processed = await self.run_once()
            if processed:
                backoff = self.poll_seconds
                continue
            self._wakeup.clear()
            try:
                await asyncio.wait_for(
                    self._wakeup.wait(), timeout=backoff + random.random() * min(backoff, 1.0)
                )
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 1.5, 10.0)

    def stop(self) -> None:
        self._stopping = True
        self._wakeup.set()

    async def run_once(self) -> bool:
        registration = self.registry.get(self.agent.agent_id, self.agent.agent_version)
        items = self.store.list_claimable_work_items(
            scope=self.scope,
            capabilities=self.agent.capabilities,
            run_id=self.run_id,
            limit=1,
        )
        if not items:
            return False
        candidate = items[0]
        try:
            validate_agent_for_work_item(registration, candidate, scope=self.scope)
            require_tools_allowed(registration, registration.tools)
        except CoordinationAuthorizationError as exc:
            self.store.decline_claim(
                ClaimDecline(
                    work_item_id=candidate["work_item_id"],
                    agent_id=self.agent.agent_id,
                    agent_version=self.agent.agent_version,
                    reason_code="preflight_denied",
                    reason_text=str(exc),
                ),
                scope=self.scope,
            )
            return True
        try:
            claimed = self.store.claim_work_item(
                candidate["work_item_id"],
                scope=self.scope,
                agent_id=self.agent.agent_id,
                agent_version=self.agent.agent_version,
                registry_snapshot_hash=self.registry.snapshot_hash,
                routing_policy_version=self.routing_policy_version,
                expected_version=int(candidate["version"]),
                lease_seconds=self.lease_seconds,
            )
        except CoordinationVersionConflictError:
            CLAIM_CONFLICTS.labels(reason="cas_conflict").inc()
            return True
        WORK_ITEMS.labels(
            status="claimed",
            capability=str(candidate.get("required_capabilities", ["unknown"])[0]),
        ).inc()
        running = self.store.transition_work_item(
            claimed["work_item_id"],
            scope=self.scope,
            expected_version=int(claimed["version"]),
            target=WorkItemStatus.RUNNING,
            actor_id=self.agent.agent_id,
            lease_epoch=int(claimed["lease_epoch"]),
        )
        heartbeat = asyncio.create_task(self._heartbeat(running["work_item_id"], int(running["lease_epoch"])))
        try:
            packet = self._build_packet(running)
            draft = await self.agent.execute(packet)
            policy_version, policy_hash, policy = self.policies.get(self.review_profile)
            reviewers = tuple(
                (f"reviewer:{group}", "v1", True)
                for group in policy.get("required_reviewers", ["review"])
            )
            published = self.publisher.publish(
                draft,
                scope=self.scope,
                run_id=running["run_id"],
                work_item_id=running["work_item_id"],
                owner_agent_id=self.agent.agent_id,
                owner_agent_version=self.agent.agent_version,
                expected_work_item_version=int(running["version"]),
                lease_epoch=int(running["lease_epoch"]),
                review_policy_version=policy_version,
                review_policy_hash=policy_hash,
                reviewer_consumers=reviewers,
            )
            return bool(published)
        except Exception as exc:
            latest = self.store.get_work_item(running["work_item_id"], scope=self.scope)
            if latest["status"] in {WorkItemStatus.CLAIMED.value, WorkItemStatus.RUNNING.value}:
                self.store.record_execution_failure(
                    running["work_item_id"],
                    scope=self.scope,
                    agent_id=self.agent.agent_id,
                    lease_epoch=int(running["lease_epoch"]),
                    expected_version=int(latest["version"]),
                    error=f"{type(exc).__name__}: {exc}",
                )
            return True
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

    async def _heartbeat(self, work_item_id: str, lease_epoch: int) -> None:
        while True:
            await asyncio.sleep(max(self.lease_seconds / 3, 1))
            self.store.heartbeat_work_item(
                work_item_id,
                scope=self.scope,
                agent_id=self.agent.agent_id,
                agent_version=self.agent.agent_version,
                lease_epoch=lease_epoch,
                lease_seconds=self.lease_seconds,
            )

    def _build_packet(self, item: dict) -> WorkPacket:
        goal_row = self.store.current_goal(item["run_id"], scope=self.scope)
        goal_data = goal_row["goal"]
        goal = RunGoal(
            run_id=item["run_id"],
            goal_version=int(goal_row["goal_version"]),
            goal=str(goal_data["goal"]),
            non_goals=tuple(goal_data.get("non_goals", ())),
            constraints=dict(goal_data.get("constraints", {})),
            completion_criteria=tuple(goal_data.get("completion_criteria", ())),
            risk_level=str(goal_data.get("risk_level", "normal")),
            data_classification=str(goal_data.get("data_classification", "private")),
            budget=dict(goal_data.get("budget", {})),
            deadline_at=goal_data.get("deadline_at"),
            source_request_id=str(goal_data.get("source_request_id", "")),
        )
        required_inputs = tuple(
            ArtifactInput(str(value["artifact_id"]), int(value["artifact_version"]))
            for value in item.get("required_artifacts", ())
        )
        work_item = WorkItem(
            work_item_id=item["work_item_id"],
            run_id=item["run_id"],
            tenant_id=item["tenant_id"],
            user_id=item["user_id"],
            goal_version=int(item["goal_version"]),
            creation_key=item["creation_key"],
            goal=str(item["goal"]["goal"]),
            non_goals=tuple(item["goal"].get("non_goals", ())),
            acceptance_criteria=tuple(item.get("acceptance_criteria", ())),
            required_capabilities=tuple(item.get("required_capabilities", ())),
            required_artifacts=required_inputs,
            required_evidence_refs=tuple(item.get("required_evidence_refs", ())),
            output_schema_ref=str(item.get("output_schema_ref") or ""),
            side_effect_class=SideEffectClass(item["side_effect_class"]),
            budget=dict(item.get("budget", {})),
            deadline_at=item.get("deadline_at"),
            status=WorkItemStatus(item["status"]),
            priority=int(item["priority"]),
            session_id=str(item.get("session_id") or ""),
            workspace_id=str(item.get("workspace_id") or ""),
            owner_agent_id=item.get("owner_agent_id"),
            owner_agent_version=item.get("owner_agent_version"),
            routing_policy_version=str(item.get("routing_policy_version") or ""),
            registry_snapshot_hash=str(item.get("registry_snapshot_hash") or ""),
            lease_epoch=int(item["lease_epoch"]),
            lease_expires_at=item.get("lease_expires_at"),
            heartbeat_at=item.get("heartbeat_at"),
            attempt=int(item["attempt"]),
            max_attempts=int(item["max_attempts"]),
            version=int(item["version"]),
        )
        artifacts = tuple(self._artifact_contract(value) for value in required_inputs)
        artifact_contents = {
            artifact.artifact_id: self.publisher.read(artifact.storage.content_ref, scope=self.scope)
            for artifact in artifacts
        }
        evidence_ids = {
            evidence_id
            for artifact in artifacts
            for evidence_id in artifact.evidence_refs
        }
        evidence_ids.update(work_item.required_evidence_refs)
        evidence = tuple(self._evidence_contract(value) for value in sorted(evidence_ids))
        registration = self.registry.get(self.agent.agent_id, self.agent.agent_version)
        return WorkPacket(
            scope=self.scope,
            goal=goal,
            work_item=work_item,
            artifacts=artifacts,
            artifact_contents=artifact_contents,
            evidence=evidence,
            allowed_tools=registration.tools,
            permission_snapshot={"level": "read" if "write" not in registration.permissions else "write"},
            trace_context={
                "run_id": work_item.run_id,
                "work_item_id": work_item.work_item_id,
                "lease_epoch": str(work_item.lease_epoch),
            },
        )

    def _artifact_contract(self, value: ArtifactInput) -> ArtifactRevision:
        row = self.store.get_artifact_revision(value.artifact_id, scope=self.scope)
        if int(row["artifact_version"]) != value.artifact_version:
            raise CoordinationVersionConflictError("required artifact version drifted")
        storage = StorageArtifactRef(
            storage_artifact_id=row["storage_artifact_id"],
            content_ref=row["content_ref"],
            content_hash=row["content_hash"],
            size_bytes=int(row["size_bytes"]),
            media_type=row["media_type"],
        )
        return ArtifactRevision(
            artifact_id=row["artifact_id"],
            artifact_series_id=row["artifact_series_id"],
            artifact_version=int(row["artifact_version"]),
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            run_id=row["run_id"],
            work_item_id=row["work_item_id"],
            artifact_type=row["artifact_type"],
            media_type=row["media_type"],
            owner_agent_id=row["owner_agent_id"],
            owner_agent_version=row["owner_agent_version"],
            storage=storage,
            evidence_refs=tuple(row.get("evidence_refs", ())),
            provenance=dict(row.get("provenance", {})),
            review_policy_version=row["review_policy_version"],
            review_policy_hash=row["review_policy_hash"],
            revision_state=ArtifactRevisionState(row["revision_state"]),
            review_state=ArtifactReviewState(row["review_state"]),
            adoption_state=ArtifactAdoptionState(row["adoption_state"]),
            supersedes_artifact_id=row.get("supersedes_artifact_id"),
            version=int(row["version"]),
        )

    def _evidence_contract(self, evidence_id: str) -> EvidenceRef:
        row = self.store.get_evidence(evidence_id, scope=self.scope)
        return EvidenceRef(
            evidence_id=row["evidence_id"],
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            run_id=row["run_id"],
            source_type=row["source_type"],
            source_ref=row["source_ref"],
            source_hash=row["source_hash"],
            locator=dict(row["locator"]),
            trust_level=row["trust_level"],
            data_classification=row["data_classification"],
            captured_at=row["captured_at"],
            expires_at=row.get("expires_at"),
            retrieval_trace_id=str(row.get("retrieval_trace_id") or ""),
        )
