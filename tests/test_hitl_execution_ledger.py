import pytest

from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import DecisionConflictError, HumanDecisionType, LedgerStatus, canonical_hash, new_id


def test_grant_is_consumed_once_and_ledger_is_fenced(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    service = HumanDecisionService(store)
    run = service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="test")
    run = store.claim_run(run["run_id"], owner="worker")
    params = {"path": "a.md"}
    interrupted = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id="execution-a",
        tenant_id="t",
        user_id="u",
        task_id=None,
        checkpoint_state={"messages": []},
        pending_calls=[{"id": "call-a", "name": "write_document", "arguments": params}],
    )
    service.decide(
        interrupted.gate_ids[0],
        ReviewerPrincipal("reviewer", "t", ("reviewer",)),
        expected_checkpoint_version=1,
        decision_id=new_id("decision"),
        decision=HumanDecisionType.APPROVE,
    )
    params_hash = canonical_hash(params)
    ledger = store.consume_grant(
        gate_id=interrupted.gate_ids[0],
        tenant_id="t",
        run_id=run["run_id"],
        execution_id="execution-a",
        step_id="step-1",
        tool_call_id="call-a",
        tool_name="write_document",
        tool_version="1",
        canonical_params_hash=params_hash,
        idempotency_key="idem-1",
        lease_epoch=run["lease_epoch"],
    )
    same = store.consume_grant(
        gate_id=interrupted.gate_ids[0],
        tenant_id="t",
        run_id=run["run_id"],
        execution_id="execution-a",
        step_id="step-1",
        tool_call_id="call-a",
        tool_name="write_document",
        tool_version="1",
        canonical_params_hash=params_hash,
        idempotency_key="idem-1",
        lease_epoch=run["lease_epoch"],
    )
    assert same["ledger_id"] == ledger["ledger_id"]
    with pytest.raises(DecisionConflictError):
        store.consume_grant(
            gate_id=interrupted.gate_ids[0],
            tenant_id="t",
            run_id=run["run_id"],
            execution_id="execution-a",
            step_id="step-2",
            tool_call_id="call-a",
            tool_name="write_document",
            tool_version="1",
            canonical_params_hash=params_hash,
            idempotency_key="idem-2",
            lease_epoch=run["lease_epoch"],
        )
    executing = store.transition_ledger(
        ledger["ledger_id"],
        expected=LedgerStatus.PREPARED,
        target=LedgerStatus.EXECUTING,
        lease_epoch=run["lease_epoch"],
    )
    assert executing["status"] == "executing"
