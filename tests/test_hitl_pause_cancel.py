from datetime import datetime, timedelta, timezone

import pytest

from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import HumanDecisionType, VersionConflictError, new_id


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    return HumanDecisionService(HITLStore(str(tmp_path / "hitl.sqlite3")))


def test_pause_is_cooperative_and_resume_uses_run_cas(service):
    run = service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="general")
    pausing = service.store.control_run(
        control_request_id=new_id("control"),
        tenant_id="t",
        run_id=run["run_id"],
        command="pause",
        expected_run_version=run["run_version"],
        requested_by="u",
    )
    assert pausing["status"] == "pausing"
    status = service.reach_control_safe_point(
        run_id=run["run_id"],
        tenant_id="t",
        execution_id=new_id("execution"),
        checkpoint_state={"messages": [], "pending_tool_calls": []},
    )
    assert status == "paused"
    paused = service.store.get_run(run["run_id"])
    resumed = service.store.control_run(
        control_request_id=new_id("control"),
        tenant_id="t",
        run_id=run["run_id"],
        command="resume",
        expected_run_version=paused["run_version"],
        requested_by="u",
    )
    assert resumed["status"] == "resuming"


def test_gate_expiry_converges_waiting_run_and_grants(service):
    run = service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="general")
    interruption = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id="execution-a",
        tenant_id="t",
        user_id="u",
        task_id=None,
        checkpoint_state={"messages": []},
        pending_calls=[{"id": "call", "name": "write_document", "arguments": {"path": "a"}}],
    )
    count = service.store.expire_pending_gates(
        now=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    )
    assert count == 1
    assert service.store.get_gate(interruption.gate_ids[0])["status"] == "expired"
    run = service.store.get_run(run["run_id"])
    assert run["status"] == "failed"
    assert run["error"] == "human gate expired"


def test_outbox_claim_lease_and_feedback_mapping_are_idempotent(service):
    run = service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="general")
    interruption = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id="execution-a",
        tenant_id="t",
        user_id="u",
        task_id=None,
        checkpoint_state={"messages": []},
        pending_calls=[{"id": "call", "name": "write_document", "arguments": {"path": "a"}}],
    )
    decision_id = new_id("decision")
    reviewer = ReviewerPrincipal("reviewer", "t", ("reviewer",))
    service.decide(
        interruption.gate_ids[0],
        reviewer,
        expected_checkpoint_version=1,
        decision_id=decision_id,
        decision=HumanDecisionType.REJECT,
        reason_text="unsafe",
    )
    # Same decision request returns the original decision and does not duplicate feedback.
    service.decide(
        interruption.gate_ids[0],
        reviewer,
        expected_checkpoint_version=1,
        decision_id=decision_id,
        decision=HumanDecisionType.REJECT,
        reason_text="unsafe",
    )
    with service.store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM human_feedback_events").fetchone()[0] == 1
    claimed = service.store.claim_events(worker_id="worker-a", limit=100)
    assert claimed
    assert service.store.claim_events(worker_id="worker-b", limit=100) == []
    assert service.store.complete_event(claimed[0]["event_id"], worker_id="worker-a") is True


def test_run_heartbeat_requires_current_owner_and_lease_epoch(service):
    run = service.ensure_run(tenant_id="tenant-a", user_id="owner", request_id="heartbeat", entrypoint="test")
    claimed = service.store.claim_run(run["run_id"], owner="worker-a", lease_seconds=60)
    refreshed = service.store.heartbeat_run(
        run["run_id"], owner="worker-a", lease_epoch=claimed["lease_epoch"], lease_seconds=60
    )
    assert refreshed["lease_expires_at"] >= claimed["lease_expires_at"]
    with pytest.raises(VersionConflictError):
        service.store.heartbeat_run(
            run["run_id"], owner="worker-b", lease_epoch=claimed["lease_epoch"], lease_seconds=60
        )
