import sqlite3

import pytest

from agents.base import AgentResponse
from agents.hitl.authorization import ReviewerPrincipal
from agents.hitl.runtime import HITLResumeWorker
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import HumanDecisionType, new_id
from agents.types import AgentType


class ToolResult:
    success = True
    data = {"written": True}
    error = None


class Manager:
    def __init__(self):
        self.calls = []

    async def call(self, name, params, context=None, **kwargs):
        self.calls.append((name, params, context, kwargs))
        assert context["hitl_ledger_id"].startswith("ledger_")
        assert not context.get("approval_granted")
        return ToolResult()


class Agent:
    def __init__(self, manager):
        self._tool_manager = manager
        self.requests = []

    async def handle(self, request):
        self.requests.append(request)
        assert request.hitl_resume_messages[-1]["role"] == "tool"
        return AgentResponse(agent_type=AgentType.GENERAL, content="completed", success=True)


@pytest.mark.asyncio
async def test_approved_run_resumes_original_agent_and_executes_side_effect_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    service = HumanDecisionService(store)
    run = service.ensure_run(tenant_id="t", user_id="u", request_id="r", entrypoint="general")
    interruption = service.interrupt_tool_calls(
        run_id=run["run_id"],
        execution_id="execution-a",
        tenant_id="t",
        user_id="u",
        task_id=None,
        checkpoint_state={
            "entrypoint": {"agent_type": "general"},
            "request_snapshot": {
                "message": "write",
                "conv_id": "c",
                "answer_mode": "standard",
            },
            "messages": [{"role": "assistant", "content": "", "tool_calls": []}],
            "scratchpad": {},
            "pending_tool_calls": [
                {"id": "provider-call", "name": "write_document", "arguments": {"path": "a.md"}}
            ],
        },
        pending_calls=[
            {"id": "provider-call", "name": "write_document", "arguments": {"path": "a.md"}}
        ],
    )
    service.decide(
        interruption.gate_ids[0],
        ReviewerPrincipal("reviewer", "t", ("reviewer",)),
        expected_checkpoint_version=1,
        decision_id=new_id("decision"),
        decision=HumanDecisionType.APPROVE,
    )
    manager = Manager()
    agent = Agent(manager)
    # Recreate service/worker to prove no in-memory approval state is required.
    restarted = HumanDecisionService(HITLStore(store.db_path))
    worker = HITLResumeWorker(restarted, lambda agent_type: agent)

    response = await worker.resume_run(run["run_id"])

    assert response.content == "completed"
    assert len(manager.calls) == 1
    assert restarted.store.get_run(run["run_id"])["status"] == "succeeded"
    assert await worker.resume_run(run["run_id"]) is None
    assert len(manager.calls) == 1
    with sqlite3.connect(store.db_path) as conn:
        ledger = conn.execute("SELECT status FROM tool_execution_ledger").fetchone()
        grant = conn.execute("SELECT status FROM approval_grants").fetchone()
    assert ledger[0] == "committed"
    assert grant[0] == "consumed"
