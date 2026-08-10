import sqlite3

import pytest

from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import (
    AuthorizationError,
    DecisionConflictError,
    HumanDecisionType,
    VersionConflictError,
    new_id,
)


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    return HumanDecisionService(HITLStore(str(tmp_path / "hitl.sqlite3")))


def _interruption(service):
    run = service.ensure_run(tenant_id="tenant-a", user_id="owner", request_id="req", entrypoint="test")
    interrupted = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id=new_id("execution"),
        tenant_id="tenant-a",
        user_id="owner",
        task_id=None,
        checkpoint_state={"messages": [], "pending_tool_calls": []},
        pending_calls=[{"id": "provider-call-1", "name": "write_document", "arguments": {"path": "a.md"}}],
    )
    return run, interrupted


def test_gate_survives_service_restart_and_decision_issues_exact_grant(service):
    run, interrupted = _interruption(service)
    restarted = HumanDecisionService(HITLStore(service.store.db_path))
    reviewer = ReviewerPrincipal("reviewer-a", "tenant-a", ("reviewer",))
    gate = restarted.get_gate(interrupted.gate_ids[0], reviewer)
    decided = restarted.decide(
        gate["gate_id"],
        reviewer,
        expected_checkpoint_version=gate["checkpoint_version"],
        decision_id=new_id("decision"),
        decision=HumanDecisionType.APPROVE,
    )
    assert decided["status"] == "approved"
    with sqlite3.connect(service.store.db_path) as conn:
        grant = conn.execute("SELECT * FROM approval_grants WHERE gate_id=?", (gate["gate_id"],)).fetchone()
    assert grant is not None
    assert restarted.store.get_run(run["run_id"])["status"] == "resuming"


def test_gate_uses_checkpoint_version_not_run_version(service):
    _, interrupted = _interruption(service)
    gate_id = interrupted.gate_ids[0]
    reviewer = ReviewerPrincipal("reviewer-a", "tenant-a", ("reviewer",))
    with pytest.raises(VersionConflictError):
        service.decide(
            gate_id,
            reviewer,
            expected_checkpoint_version=999,
            decision_id=new_id("decision"),
            decision=HumanDecisionType.APPROVE,
        )


def test_multi_stage_review_creates_next_gate_and_only_final_stage_issues_grant(service):
    run = service.ensure_run(tenant_id="tenant-a", user_id="owner", request_id="req-stage", entrypoint="test")
    interrupted = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id=new_id("execution"),
        tenant_id="tenant-a",
        user_id="owner",
        task_id=None,
        checkpoint_state={"messages": []},
        pending_calls=[{
            "id": "call-stage",
            "name": "write_document",
            "arguments": {"path": "reviewed.md"},
            "reviewer_policy": {
                "separation_of_duty": True,
                "stages": [
                    {"roles": ["reviewer"]},
                    {"roles": ["operator"]},
                ]
            },
        }],
    )
    first = service.get_gate(
        interrupted.gate_ids[0], ReviewerPrincipal("reviewer-a", "tenant-a", ("reviewer",))
    )
    service.decide(
        first["gate_id"],
        ReviewerPrincipal("reviewer-a", "tenant-a", ("reviewer",)),
        expected_checkpoint_version=first["checkpoint_version"],
        decision_id=new_id("decision"),
        decision=HumanDecisionType.APPROVE,
    )
    pending = service.store.list_gates(tenant_id="tenant-a", status="pending", run_id=run["run_id"])
    assert len(pending) == 1
    assert pending[0]["review_stage"] == 2
    assert pending[0]["parent_gate_id"] == first["gate_id"]
    with sqlite3.connect(service.store.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM approval_grants").fetchone()[0] == 0
    second = service.get_gate(
        pending[0]["gate_id"], ReviewerPrincipal("operator-a", "tenant-a", ("operator",))
    )
    with pytest.raises(AuthorizationError):
        service.decide(
            second["gate_id"],
            ReviewerPrincipal("reviewer-a", "tenant-a", ("operator",)),
            expected_checkpoint_version=second["checkpoint_version"],
            decision_id=new_id("decision"),
            decision=HumanDecisionType.APPROVE,
        )
    service.decide(
        second["gate_id"],
        ReviewerPrincipal("operator-a", "tenant-a", ("operator",)),
        expected_checkpoint_version=second["checkpoint_version"],
        decision_id=new_id("decision"),
        decision=HumanDecisionType.APPROVE,
    )
    with sqlite3.connect(service.store.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM approval_grants").fetchone()[0] == 1
    assert service.store.get_run(run["run_id"])["status"] == "resuming"


def test_decision_id_is_idempotent_but_hash_conflict_fails(service):
    _, interrupted = _interruption(service)
    gate_id = interrupted.gate_ids[0]
    reviewer = ReviewerPrincipal("reviewer-a", "tenant-a", ("reviewer",))
    decision_id = new_id("decision")
    first = service.decide(
        gate_id,
        reviewer,
        expected_checkpoint_version=1,
        decision_id=decision_id,
        decision=HumanDecisionType.APPROVE,
    )
    second = service.decide(
        gate_id,
        reviewer,
        expected_checkpoint_version=1,
        decision_id=decision_id,
        decision=HumanDecisionType.APPROVE,
    )
    assert first["decision_id"] == second["decision_id"]
    with pytest.raises(DecisionConflictError):
        service.decide(
            gate_id,
            reviewer,
            expected_checkpoint_version=1,
            decision_id=decision_id,
            decision=HumanDecisionType.REJECT,
        )


def test_cross_tenant_and_plain_user_cannot_decide(service):
    _, interrupted = _interruption(service)
    with pytest.raises(Exception):
        service.get_gate(interrupted.gate_ids[0], ReviewerPrincipal("x", "tenant-b", ("reviewer",)))
    with pytest.raises(AuthorizationError):
        service.decide(
            interrupted.gate_ids[0],
            ReviewerPrincipal("owner", "tenant-a", ("user",)),
            expected_checkpoint_version=1,
            decision_id=new_id("decision"),
            decision=HumanDecisionType.APPROVE,
        )
