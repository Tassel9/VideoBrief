from dataclasses import replace

import pytest

from agents.coordination.errors import InvalidCoordinationTransitionError
from agents.coordination.state_machine import (
    validate_adoption_transition,
    validate_completion_gate,
    validate_review_transition,
    validate_work_item_transition,
)
from agents.coordination.types import (
    ArtifactAdoptionState,
    ArtifactReviewState,
    PrincipalScope,
    WorkItem,
    WorkItemStatus,
    canonical_json,
    to_dict,
)


def test_coordination_contract_is_stable_json_and_framework_independent():
    item = WorkItem(
        work_item_id="work_item_1",
        run_id="run_1",
        tenant_id="tenant-a",
        user_id="user-a",
        goal_version=1,
        creation_key="create-1",
        goal="analyze",
        acceptance_criteria=("grounded",),
        required_capabilities=("general_analysis",),
        status=WorkItemStatus.READY,
    )
    payload = to_dict(item)
    assert payload["schema_version"] == 1
    assert payload["status"] == "ready"
    assert canonical_json(payload) == canonical_json(to_dict(replace(item)))
    assert to_dict(PrincipalScope("tenant-a", "user-a"))["tenant_id"] == "tenant-a"


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (WorkItemStatus.PROPOSED, WorkItemStatus.READY),
        (WorkItemStatus.READY, WorkItemStatus.CLAIMED),
        (WorkItemStatus.CLAIMED, WorkItemStatus.RUNNING),
        (WorkItemStatus.RUNNING, WorkItemStatus.SUBMITTED),
        (WorkItemStatus.SUBMITTED, WorkItemStatus.REVIEWING),
        (WorkItemStatus.REVIEWING, WorkItemStatus.ACCEPTED),
    ],
)
def test_legal_work_item_transitions(current, target):
    validate_work_item_transition(current, target)


def test_terminal_and_double_state_transitions_fail_closed():
    with pytest.raises(InvalidCoordinationTransitionError):
        validate_work_item_transition(WorkItemStatus.ACCEPTED, WorkItemStatus.READY)
    with pytest.raises(InvalidCoordinationTransitionError):
        validate_review_transition(ArtifactReviewState.ACCEPTED, ArtifactReviewState.REWORK_REQUESTED)
    with pytest.raises(InvalidCoordinationTransitionError):
        validate_adoption_transition(ArtifactAdoptionState.ADOPTED, ArtifactAdoptionState.NOT_ADOPTED)


def test_completion_gate_rejects_nonterminal_required_and_unreviewed_final_artifacts():
    with pytest.raises(InvalidCoordinationTransitionError, match="non-terminal"):
        validate_completion_gate(
            [{"work_item_id": "w", "status": "blocked", "required": True}], []
        )
    with pytest.raises(InvalidCoordinationTransitionError, match="required work"):
        validate_completion_gate(
            [{"work_item_id": "w", "status": "rejected", "required": True}], []
        )
    with pytest.raises(InvalidCoordinationTransitionError, match="passed review"):
        validate_completion_gate(
            [{"work_item_id": "w", "status": "accepted", "required": True}],
            [
                {
                    "artifact_id": "a",
                    "selected_for_final": True,
                    "review_state": "pending",
                    "adoption_state": "pending",
                }
            ],
        )


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ({"unresolved_high_issues": 1}, "high-severity"),
        ({"pending_recovery_gates": 1}, "pending recovery"),
        ({"required_dead_letters": 1}, "dead letters"),
    ],
)
def test_completion_gate_blocks_unresolved_safety_conditions(argument, message):
    with pytest.raises(InvalidCoordinationTransitionError, match=message):
        validate_completion_gate(
            [{"work_item_id": "w", "status": "accepted", "required": True}],
            [
                {
                    "artifact_id": "a",
                    "selected_for_final": True,
                    "review_state": "accepted",
                    "adoption_state": "pending",
                }
            ],
            **argument,
        )
