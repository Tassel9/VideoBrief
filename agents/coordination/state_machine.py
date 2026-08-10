"""Deterministic state transitions and completion gates."""

from __future__ import annotations

from collections.abc import Iterable

from agents.coordination.errors import InvalidCoordinationTransitionError
from agents.coordination.types import (
    ArtifactAdoptionState,
    ArtifactReviewState,
    ArtifactRevisionState,
    WorkItemStatus,
)

TERMINAL_WORK_ITEM_STATUSES = frozenset(
    {
        WorkItemStatus.ACCEPTED,
        WorkItemStatus.REJECTED,
        WorkItemStatus.FAILED,
        WorkItemStatus.CANCELLED,
    }
)

RECOVERABLE_WORK_ITEM_STATUSES = frozenset(status for status in WorkItemStatus if status not in TERMINAL_WORK_ITEM_STATUSES)

WORK_ITEM_TRANSITIONS: dict[WorkItemStatus, frozenset[WorkItemStatus]] = {
    WorkItemStatus.PROPOSED: frozenset({WorkItemStatus.READY, WorkItemStatus.BLOCKED, WorkItemStatus.CANCELLED}),
    WorkItemStatus.READY: frozenset({WorkItemStatus.CLAIMED, WorkItemStatus.BLOCKED, WorkItemStatus.CANCELLED}),
    WorkItemStatus.CLAIMED: frozenset(
        {WorkItemStatus.RUNNING, WorkItemStatus.READY, WorkItemStatus.BLOCKED, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}
    ),
    WorkItemStatus.RUNNING: frozenset(
        {WorkItemStatus.SUBMITTED, WorkItemStatus.READY, WorkItemStatus.BLOCKED, WorkItemStatus.WAITING_HUMAN, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}
    ),
    WorkItemStatus.SUBMITTED: frozenset({WorkItemStatus.REVIEWING, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}),
    WorkItemStatus.REVIEWING: frozenset(
        {
            WorkItemStatus.ACCEPTED,
            WorkItemStatus.REWORK,
            WorkItemStatus.REJECTED,
            WorkItemStatus.WAITING_HUMAN,
            WorkItemStatus.FAILED,
            WorkItemStatus.CANCELLED,
        }
    ),
    WorkItemStatus.REWORK: frozenset({WorkItemStatus.READY, WorkItemStatus.WAITING_HUMAN, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}),
    WorkItemStatus.BLOCKED: frozenset({WorkItemStatus.READY, WorkItemStatus.WAITING_HUMAN, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}),
    WorkItemStatus.WAITING_HUMAN: frozenset(
        {WorkItemStatus.READY, WorkItemStatus.REVIEWING, WorkItemStatus.ACCEPTED, WorkItemStatus.REJECTED, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}
    ),
    WorkItemStatus.ACCEPTED: frozenset(),
    WorkItemStatus.REJECTED: frozenset(),
    WorkItemStatus.FAILED: frozenset(),
    WorkItemStatus.CANCELLED: frozenset(),
}

REVISION_TRANSITIONS: dict[ArtifactRevisionState, frozenset[ArtifactRevisionState]] = {
    ArtifactRevisionState.PUBLISHED: frozenset({ArtifactRevisionState.SUPERSEDED, ArtifactRevisionState.WITHDRAWN}),
    ArtifactRevisionState.SUPERSEDED: frozenset(),
    ArtifactRevisionState.WITHDRAWN: frozenset(),
}

REVIEW_TRANSITIONS: dict[ArtifactReviewState, frozenset[ArtifactReviewState]] = {
    ArtifactReviewState.PENDING: frozenset(
        {
            ArtifactReviewState.ACCEPTED,
            ArtifactReviewState.REWORK_REQUESTED,
            ArtifactReviewState.REJECTED,
            ArtifactReviewState.ESCALATED,
        }
    ),
    ArtifactReviewState.ACCEPTED: frozenset(),
    ArtifactReviewState.REWORK_REQUESTED: frozenset(),
    ArtifactReviewState.REJECTED: frozenset(),
    ArtifactReviewState.ESCALATED: frozenset({ArtifactReviewState.ACCEPTED, ArtifactReviewState.REJECTED, ArtifactReviewState.REWORK_REQUESTED}),
}

ADOPTION_TRANSITIONS: dict[ArtifactAdoptionState, frozenset[ArtifactAdoptionState]] = {
    ArtifactAdoptionState.PENDING: frozenset({ArtifactAdoptionState.ADOPTED, ArtifactAdoptionState.NOT_ADOPTED}),
    ArtifactAdoptionState.ADOPTED: frozenset(),
    ArtifactAdoptionState.NOT_ADOPTED: frozenset(),
}


def _validate(current, target, transitions, label: str) -> None:
    if target not in transitions[current]:
        raise InvalidCoordinationTransitionError(f"{label} cannot transition {current.value} -> {target.value}")


def validate_work_item_transition(current: WorkItemStatus | str, target: WorkItemStatus | str) -> None:
    _validate(WorkItemStatus(current), WorkItemStatus(target), WORK_ITEM_TRANSITIONS, "work item")


def validate_revision_transition(current: ArtifactRevisionState | str, target: ArtifactRevisionState | str) -> None:
    _validate(ArtifactRevisionState(current), ArtifactRevisionState(target), REVISION_TRANSITIONS, "artifact revision")


def validate_review_transition(current: ArtifactReviewState | str, target: ArtifactReviewState | str) -> None:
    _validate(ArtifactReviewState(current), ArtifactReviewState(target), REVIEW_TRANSITIONS, "artifact review")


def validate_adoption_transition(current: ArtifactAdoptionState | str, target: ArtifactAdoptionState | str) -> None:
    _validate(ArtifactAdoptionState(current), ArtifactAdoptionState(target), ADOPTION_TRANSITIONS, "artifact adoption")


def validate_completion_gate(
    work_items: Iterable[dict],
    artifacts: Iterable[dict],
    *,
    unresolved_high_issues: int = 0,
    pending_recovery_gates: int = 0,
    required_dead_letters: int = 0,
) -> None:
    nonterminal = [item["work_item_id"] for item in work_items if WorkItemStatus(item["status"]) not in TERMINAL_WORK_ITEM_STATUSES]
    if nonterminal:
        raise InvalidCoordinationTransitionError("run has non-terminal work items: " + ",".join(nonterminal))
    unresolved_required = [
        item["work_item_id"]
        for item in work_items
        if item.get("required", True)
        and WorkItemStatus(item["status"]) in {WorkItemStatus.REJECTED, WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}
        and not item.get("replacement_satisfied", False)
    ]
    if unresolved_required:
        raise InvalidCoordinationTransitionError("required work items are unresolved: " + ",".join(unresolved_required))
    invalid_artifacts = [
        item["artifact_id"]
        for item in artifacts
        if item.get("selected_for_final")
        and (
            item.get("review_state") != ArtifactReviewState.ACCEPTED.value
            or item.get("adoption_state") not in {ArtifactAdoptionState.PENDING.value, ArtifactAdoptionState.ADOPTED.value}
        )
    ]
    if invalid_artifacts:
        raise InvalidCoordinationTransitionError("final artifacts have not passed review: " + ",".join(invalid_artifacts))
    if unresolved_high_issues:
        raise InvalidCoordinationTransitionError("run has unresolved high-severity review issues")
    if pending_recovery_gates:
        raise InvalidCoordinationTransitionError("run has pending recovery gates")
    if required_dead_letters:
        raise InvalidCoordinationTransitionError("run has required event delivery dead letters")
