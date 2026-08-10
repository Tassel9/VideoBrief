from unittest.mock import AsyncMock

import pytest

import agents.hitl.runtime as hitl_runtime
from agents.base import BaseAgent, Request
from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.types import AgentType
from core.llm_client import LLMResponse, LLMTextBlock


class MockMessages:
    def __init__(self):
        self.create = AsyncMock()


class MockClient:
    def __init__(self):
        self.messages = MockMessages()


class ApprovalToolManager:
    def __init__(self):
        self._tools = {"write_document": object()}
        self.calls = []

    def get_function_definitions_for_agent(self, agent_type):
        return [{
            "type": "function",
            "function": {
                "name": "write_document",
                "description": "write",
                "parameters": {"type": "object", "properties": {}},
            },
        }]

    async def call(self, name, params, context=None, **kwargs):
        self.calls.append((name, params, context))

        class Result:
            success = False
            error = "approval_required"
            data = {
                "approval_required": True,
                "risk_level": "high",
                "risk_snapshot": {"action": "require_approval"},
            }

        return Result()


class Agent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "test"


@pytest.mark.asyncio
async def test_react_approval_persists_checkpoint_and_exits_without_tool_observation(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HITL_CHECKPOINT_ENABLED", "1")
    monkeypatch.setenv("HITL_UNIFIED_API_ENABLED", "1")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    service = HumanDecisionService(HITLStore(str(tmp_path / "hitl.sqlite3")))
    hitl_runtime._service = service
    client = MockClient()
    client.messages.create.return_value = LLMResponse(
        content=[
            LLMTextBlock(
                text="I will write.",
                tool_calls=[{
                    "id": "provider-call-1",
                    "name": "write_document",
                    "arguments": {"path": "report.md", "content": "body"},
                }],
            )
        ],
        raw={},
    )
    agent = Agent(client=client, model="test")
    manager = ApprovalToolManager()
    agent.inject_tool_manager(manager)
    request = Request(message="write report", user_id="owner", conv_id="conv", tenant_id="tenant-a")

    response = await agent.handle(request)

    assert response.success is False
    assert response.interrupted is not None
    assert response.interrupted.run_id == request.run_id
    assert response.interrupted.gate_ids
    assert client.messages.create.await_count == 1
    assert len(manager.calls) == 1
    run = service.store.get_run(request.run_id)
    assert run["status"] == "waiting_human"
    checkpoint = service.store.latest_checkpoint(request.run_id)
    restored = service.get_checkpoint_state(
        checkpoint["checkpoint_id"], tenant_id="tenant-a", run_id=request.run_id
    )
    assert restored["pending_tool_calls"][0]["id"] == "provider-call-1"
    events = service.store.list_events(run_id=request.run_id, tenant_id="tenant-a")
    assert [event["event_type"] for event in events][-2:] == ["gate_created", "run_interrupted"]
