from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents.base import BaseAgent, Request
from agents.types import AgentType


class FakeAgent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "test"

    async def _manage_message_window(self, messages, max_messages=6):
        return None


class Result:
    success = True
    data = {"ok": True}
    cached = False
    latency_ms = 1.0


class DynamicToolManager:
    def __init__(self):
        self.connected = False

    def get_function_definitions_for_agent(self, agent_type, context=None):
        tools = [{
            "type": "function",
            "function": {
                "name": "connect_mcp",
                "description": "connect",
                "parameters": {"type": "object", "properties": {}},
            },
        }]
        if self.connected:
            tools.append({
                "type": "function",
                "function": {
                    "name": "mcp__mock__echo",
                    "description": "echo",
                    "parameters": {"type": "object", "properties": {}},
                },
            })
        return tools

    async def call(self, name, params, context=None, **kwargs):
        if name == "connect_mcp":
            self.connected = True
        return Result()


@pytest.mark.asyncio
async def test_handle_uses_request_time_tools_when_available_tools_cache_is_empty():
    agent = FakeAgent(client=SimpleNamespace(), model="test")
    agent._available_tools = []
    manager = DynamicToolManager()
    agent.inject_tool_manager(manager)
    agent._available_tools = []

    called = False

    async def fake_react(req):
        nonlocal called
        called = True
        return SimpleNamespace(success=True, content="react")

    agent._handle_react_with_fallback = fake_react
    response = await agent.handle(Request(message="x", user_id="u", conv_id="c"))

    assert called is True
    assert response.content == "react"


@pytest.mark.asyncio
async def test_react_refreshes_tools_after_connect_mcp_step():
    from core.llm_client import LLMResponse, LLMTextBlock

    client = SimpleNamespace(messages=SimpleNamespace(create=None))
    agent = FakeAgent(client=client, model="test")
    agent._max_react_steps = 2
    manager = DynamicToolManager()
    agent.inject_tool_manager(manager)
    tools_seen = []

    async def fake_call_llm(*, system_prompt, messages, tools, **kwargs):
        tools_seen.append([tool["function"]["name"] for tool in tools])
        if len(tools_seen) == 1:
            return {
                "content": "connect",
                "tool_calls": [{
                    "id": "call-1",
                    "name": "connect_mcp",
                    "arguments": {"server_name": "mock"},
                }],
                "usage": None,
            }
        return {"content": "done", "tool_calls": None, "usage": None, "generation": {}}

    agent._call_llm_with_tools = fake_call_llm

    response = await agent.handle(Request(message="x", user_id="u", conv_id="c"))

    assert response.success is True
    assert tools_seen[0] == ["connect_mcp"]
    assert "mcp__mock__echo" in tools_seen[1]
