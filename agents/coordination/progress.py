"""Deterministic progress assessment for the dynamic EvidenceBoard loop."""

from __future__ import annotations

from dataclasses import dataclass

from agents.coordination.types import (
    ArtifactInput,
    PrincipalScope,
    ProgressDecision,
    SideEffectClass,
    WorkItem,
    WorkItemStatus,
    canonical_hash,
    new_coordination_id,
)


@dataclass(frozen=True)
class ProgressLimits:
    max_rounds: int = 12
    max_replans: int = 2
    max_concurrent_work_items: int = 8


class RuleBasedProgressAssessor:
    """Create only the next useful work, never a precomputed execution graph."""

    def __init__(self, limits: ProgressLimits | None = None):
        self.limits = limits or ProgressLimits()

    def assess(
        self,
        board: dict,
        *,
        scope: PrincipalScope,
        trigger_event_seq: int | None,
    ) -> ProgressDecision:
        run = board["run"]
        goal_row = board["goal"]
        goal = goal_row["goal"]
        previous = board.get("progress")
        ledger_version = int(previous["ledger_version"]) if previous else 0
        decision_key = canonical_hash(
            {
                "run_id": run["run_id"],
                "run_version": run["run_version"],
                "ledger_version": ledger_version,
                "trigger_event_seq": trigger_event_seq,
                "snapshot_hash": board["snapshot_hash"],
            }
        )
        work_items = board["work_items"]
        artifacts = board["artifacts"]
        if ledger_version >= self.limits.max_rounds:
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                stalled=True,
                next_action="escalate",
                reason="coordination round limit reached",
            )
        if not work_items:
            initial = self._initial_work_items(
                run_id=run["run_id"],
                scope=scope,
                goal_version=int(goal_row["goal_version"]),
                goal=str(goal["goal"]),
                completion_criteria=tuple(goal.get("completion_criteria", ())),
                evidence_refs=tuple(item["evidence_id"] for item in board.get("evidence", ())),
            )
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                forward_progress=True,
                new_work_items=initial,
                next_action="dispatch",
                reason="created capability-specific initial work",
            )
        active = {
            WorkItemStatus.PROPOSED.value,
            WorkItemStatus.READY.value,
            WorkItemStatus.CLAIMED.value,
            WorkItemStatus.RUNNING.value,
            WorkItemStatus.SUBMITTED.value,
            WorkItemStatus.REVIEWING.value,
            WorkItemStatus.REWORK.value,
        }
        if any(item["status"] in active for item in work_items):
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                forward_progress=True,
                next_action="wait",
                reason="work remains in progress",
            )
        blocked = [
            item for item in work_items
            if item["status"] in {WorkItemStatus.BLOCKED.value, WorkItemStatus.WAITING_HUMAN.value}
        ]
        if blocked:
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                stalled=True,
                unresolved_questions=tuple(str(item.get("wait_reason") or item["work_item_id"]) for item in blocked),
                next_action="escalate",
                reason="work is blocked or waiting for human input",
            )
        unresolved = [
            item for item in work_items
            if item.get("required", True)
            and item["status"] in {
                WorkItemStatus.REJECTED.value,
                WorkItemStatus.FAILED.value,
                WorkItemStatus.CANCELLED.value,
            }
        ]
        if unresolved:
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                stalled=True,
                unresolved_questions=tuple(item["work_item_id"] for item in unresolved),
                next_action="escalate",
                reason="required work ended without an accepted replacement",
            )
        accepted = [
            ArtifactInput(item["artifact_id"], int(item["artifact_version"]))
            for item in artifacts
            if item["review_state"] == "accepted" and item["revision_state"] == "published"
        ]
        synthesis_items = [
            item for item in work_items if "synthesis" in item.get("required_capabilities", ())
        ]
        if (
            not synthesis_items
            and len(accepted) >= 2
            and all(item["status"] == WorkItemStatus.ACCEPTED.value for item in work_items)
        ):
            synthesis = WorkItem(
                work_item_id=new_coordination_id("work_item"),
                run_id=run["run_id"],
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                goal_version=int(goal_row["goal_version"]),
                creation_key=canonical_hash(
                    {
                        "run_id": run["run_id"],
                        "goal_version": goal_row["goal_version"],
                        "capability": "synthesis",
                        "artifacts": [item.artifact_id for item in accepted],
                    }
                ),
                goal="Synthesize the accepted specialist artifacts into one grounded final answer.",
                acceptance_criteria=tuple(goal.get("completion_criteria", ()))
                or ("preserve supported conclusions and surface conflicts",),
                required_capabilities=("synthesis",),
                required_artifacts=tuple(accepted),
                required_evidence_refs=tuple(
                    sorted(
                        {
                            evidence_id
                            for artifact in artifacts
                            if artifact["artifact_id"] in {item.artifact_id for item in accepted}
                            for evidence_id in artifact.get("evidence_refs", ())
                        }
                    )
                ),
                side_effect_class=SideEffectClass.READ_ONLY,
                status=WorkItemStatus.READY,
            )
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                forward_progress=True,
                new_work_items=(synthesis,),
                next_action="dispatch",
                reason="created synthesis work from accepted specialist artifacts",
            )
        synthesis_ids = {item["work_item_id"] for item in synthesis_items}
        final_candidates = tuple(
            ArtifactInput(item["artifact_id"], int(item["artifact_version"]))
            for item in artifacts
            if item["work_item_id"] in synthesis_ids
            and item["review_state"] == "accepted"
            and item["revision_state"] == "published"
        )
        if final_candidates and all(item["status"] == WorkItemStatus.ACCEPTED.value for item in work_items):
            return self._decision(
                decision_key,
                run,
                ledger_version,
                trigger_event_seq,
                goal_satisfied=True,
                forward_progress=True,
                final_artifacts=final_candidates,
                next_action="finalize",
                reason="all required work and review gates are satisfied",
            )
        return self._decision(
            decision_key,
            run,
            ledger_version,
            trigger_event_seq,
            stalled=True,
            next_action="escalate",
            reason="board reached an unresolvable state",
        )

    @staticmethod
    def _initial_work_items(
        *,
        run_id: str,
        scope: PrincipalScope,
        goal_version: int,
        goal: str,
        completion_criteria: tuple[str, ...],
        evidence_refs: tuple[str, ...],
    ) -> tuple[WorkItem, ...]:
        criteria = completion_criteria or ("answer the requested document task",)
        definitions = (
            ("general_analysis", "Produce an evidence-grounded general analysis."),
            ("technical_analysis", "Produce an independent technical analysis and identify risks."),
        )
        return tuple(
            WorkItem(
                work_item_id=new_coordination_id("work_item"),
                run_id=run_id,
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                goal_version=goal_version,
                creation_key=canonical_hash(
                    {"run_id": run_id, "goal_version": goal_version, "capability": capability}
                ),
                goal=f"{instruction}\nUser goal: {goal}",
                acceptance_criteria=criteria,
                required_capabilities=(capability,),
                required_evidence_refs=evidence_refs,
                side_effect_class=SideEffectClass.READ_ONLY,
                status=WorkItemStatus.READY,
            )
            for capability, instruction in definitions
        )

    @staticmethod
    def _decision(
        decision_key: str,
        run: dict,
        ledger_version: int,
        trigger_event_seq: int | None,
        *,
        goal_satisfied: bool = False,
        forward_progress: bool = False,
        stalled: bool = False,
        unresolved_questions: tuple[str, ...] = (),
        new_work_items: tuple[WorkItem, ...] = (),
        final_artifacts: tuple[ArtifactInput, ...] = (),
        next_action: str,
        reason: str,
    ) -> ProgressDecision:
        return ProgressDecision(
            decision_key=decision_key,
            expected_run_version=int(run["run_version"]),
            expected_ledger_version=ledger_version,
            trigger_event_seq=trigger_event_seq,
            goal_satisfied=goal_satisfied,
            forward_progress=forward_progress,
            stalled=stalled,
            unresolved_questions=unresolved_questions,
            new_work_items=new_work_items,
            final_artifacts=final_artifacts,
            next_action=next_action,
            reason_summary=reason,
        )
