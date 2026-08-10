import pytest

from agents.coordination.hitl import CoordinationGateService
from agents.coordination.sqlite_store import CoordinationStore
from agents.coordination.types import PrincipalScope
from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.types import HumanDecisionType, InvalidTransitionError


@pytest.fixture
def gate_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("HITL_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    store = CoordinationStore(str(tmp_path / "coordination-hitl.sqlite3"))
    return store, CoordinationGateService(store)


def test_collaboration_gate_is_typed_encrypted_and_resumes_only_after_decision(gate_runtime):
    store, gates = gate_runtime
    scope = PrincipalScope("tenant-a", "user-a")
    run_id = store.create_run(scope=scope, request_id="request", goal="analyze")["run"]["run_id"]
    gate = gates.create_gate(
        run_id=run_id,
        scope=scope,
        subject_type="run",
        subject_id=run_id,
        subject_version="1",
        reason_code="coordination_stall",
        summary="no eligible specialist",
        checkpoint_state={"event_cursor": 1, "reason": "no eligible specialist"},
    )

    waiting = store.get_run(run_id, scope=scope)
    assert gate["gate_type"] == "collaboration_review"
    assert waiting["status"] == "waiting_human"
    checkpoint = store.hitl.get_checkpoint(gate["checkpoint_id"])
    assert "no eligible specialist" not in checkpoint["state_json"]

    decided = gates.decisions.decide(
        gate["gate_id"],
        ReviewerPrincipal("reviewer-a", scope.tenant_id, ("reviewer",)),
        expected_checkpoint_version=int(gate["checkpoint_version"]),
        decision_id="decision-1",
        decision=HumanDecisionType.APPROVE,
        resolution_code="resume_collaboration",
    )
    assert decided["status"] == "approved"
    assert store.get_run(run_id, scope=scope)["status"] == "resuming"
    gates.materialize_resolution(
        gate["gate_id"],
        scope=scope,
        principal=ReviewerPrincipal("reviewer-a", scope.tenant_id, ("reviewer",)),
    )
    assert store.get_run(run_id, scope=scope)["status"] == "running"


def test_collaboration_gate_rejects_unlisted_resolution_code(gate_runtime):
    store, gates = gate_runtime
    scope = PrincipalScope("tenant-a", "user-a")
    run_id = store.create_run(scope=scope, request_id="request", goal="analyze")["run"]["run_id"]
    gate = gates.create_gate(
        run_id=run_id,
        scope=scope,
        subject_type="run",
        subject_id=run_id,
        subject_version="1",
        reason_code="coordination_stall",
        summary="needs review",
        checkpoint_state={"event_cursor": 1},
    )

    with pytest.raises(InvalidTransitionError, match="resolution"):
        gates.decisions.decide(
            gate["gate_id"],
            ReviewerPrincipal("reviewer-a", scope.tenant_id, ("reviewer",)),
            expected_checkpoint_version=int(gate["checkpoint_version"]),
            decision_id="decision-2",
            decision=HumanDecisionType.APPROVE,
            resolution_code="bypass_review_policy",
        )
