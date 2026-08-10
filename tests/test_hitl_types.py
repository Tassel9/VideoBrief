import re

import pytest

from agents.hitl.types import (
    GateStatus,
    GateType,
    HumanDecisionType,
    InvalidTransitionError,
    RunStatus,
    gate_status_for_decision,
    new_id,
    validate_run_transition,
)


def test_durable_ids_use_typed_full_uuid():
    value = new_id("run")
    assert re.fullmatch(r"run_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", value)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (RunStatus.QUEUED, RunStatus.RUNNING),
        (RunStatus.RUNNING, RunStatus.WAITING_HUMAN),
        (RunStatus.WAITING_HUMAN, RunStatus.RESUMING),
        (RunStatus.PAUSING, RunStatus.PAUSED),
        (RunStatus.CANCELLING, RunStatus.CANCELLED),
    ],
)
def test_legal_run_transitions(current, target):
    validate_run_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (RunStatus.SUCCEEDED, RunStatus.RUNNING),
        (RunStatus.CANCELLED, RunStatus.RESUMING),
        (RunStatus.WAITING_HUMAN, RunStatus.RUNNING),
        (RunStatus.PAUSED, RunStatus.WAITING_HUMAN),
    ],
)
def test_illegal_run_transitions_fail_closed(current, target):
    with pytest.raises(InvalidTransitionError):
        validate_run_transition(current, target)


def test_gate_decision_state_and_resolution_allowlist():
    assert gate_status_for_decision(GateType.TOOL_APPROVAL, HumanDecisionType.APPROVE) == GateStatus.APPROVED
    assert (
        gate_status_for_decision(
            GateType.RECOVERY_CONFIRMATION,
            HumanDecisionType.APPROVE,
            resolution_code="confirm_executed_and_skip",
        )
        == GateStatus.APPROVED
    )
    with pytest.raises(InvalidTransitionError):
        gate_status_for_decision(GateType.RECOVERY_CONFIRMATION, HumanDecisionType.REJECT)
    with pytest.raises(InvalidTransitionError):
        gate_status_for_decision(GateType.RECOVERY_CONFIRMATION, HumanDecisionType.APPROVE)
    with pytest.raises(InvalidTransitionError):
        gate_status_for_decision(
            GateType.RECOVERY_CONFIRMATION,
            HumanDecisionType.APPROVE,
            resolution_code="cancel_and_investigate",
        )
    with pytest.raises(InvalidTransitionError):
        gate_status_for_decision(
            GateType.RECOVERY_CONFIRMATION,
            HumanDecisionType.CANCEL,
            resolution_code="confirm_executed_and_skip",
        )
