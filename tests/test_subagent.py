from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from agents.base import AgentResponse, Request
from agents.subagent import (
    SUBAGENT_PARENT_CACHE_KEY,
    SubagentResult,
    _cache_key,
    allowed_tools_for_subagent,
    spawn_subagent,
)
from agents.types import AgentType
from core.llm_client import LLMResponse, LLMTextBlock
from mcp.tool_manager import ToolContext, ToolResult


def _llm_response(text=None, tool_calls=None):
    return LLMResponse(
        content=[LLMTextBlock(text=text, tool_calls=tool_calls)],
        raw={},
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            return _llm_response(text="final")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeClient:
    def __init__(self, responses):
        self.messages = FakeMessages(responses)


class FakeToolManager:
    def __init__(self, *, data=None, success=True, error=None):
        self.calls = []
        self.data = data if data is not None else {"ok": True}
        self.success = success
        self.error = error

    def get_function_definitions(self, names=None):
        names = names or []
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"{name} tool",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in names
        ]

    async def call(self, name, params, context=None, request=None, use_cache=True, **kwargs):
        context = context or {}
        context["_tool_context"] = ToolContext(
            request_id=getattr(request, "request_id", ""),
            user_id=getattr(request, "user_id", ""),
            conv_id=getattr(request, "conv_id", ""),
            doc_id=getattr(request, "doc_id", None),
            agent_id=getattr(request, "agent_id", ""),
            permission_level=getattr(request, "permission_level", "default"),
            web_search_enabled=getattr(request, "web_search_enabled", False),
            request=request,
        )
        self.calls.append({
            "name": name,
            "params": params,
            "context": context,
            "request": request,
            "use_cache": use_cache,
        })
        return ToolResult(
            success=self.success,
            data=self.data,
            tool_name=name,
            error=self.error,
            latency_ms=3.0,
        )


class TestSubagentIsolation(unittest.TestCase):
    def test_web_search_is_parent_gated(self):
        parent = Request(message="p", user_id="u", conv_id="c", web_search_enabled=False)
        self.assertNotIn("web_search", allowed_tools_for_subagent("research", parent))
        parent.web_search_enabled = True
        self.assertIn("web_search", allowed_tools_for_subagent("research", parent))

    def test_review_profile_adds_proofread(self):
        parent = Request(message="p", user_id="u", conv_id="c")
        self.assertIn("doc_proofread", allowed_tools_for_subagent("review", parent))
        self.assertNotIn("doc_proofread", allowed_tools_for_subagent("research", parent))

    def test_blocks_write_tool_without_calling_manager(self):
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "write_document",
                "arguments": {"path": "x"},
            }]),
            _llm_response(text="done"),
        ])
        manager = FakeToolManager()
        parent = Request(message="parent", user_id="u1", conv_id="c1")

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="do readonly work",
            parent_request=parent,
            max_steps=3,
        ))

        self.assertTrue(result.success)
        self.assertEqual(manager.calls, [])
        self.assertEqual(result.tool_traces[0].tool_name, "write_document")
        self.assertFalse(result.tool_traces[0].success)
        self.assertEqual(result.tool_traces[0].error, "tool_not_allowed")

    def test_tool_context_is_readonly_and_scratchpad_isolated(self):
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "doc_search",
                "arguments": {"query": "risk"},
            }]),
            _llm_response(text="found"),
        ])
        manager = FakeToolManager(data={"hit": "risk"})
        parent = Request(
            message="parent",
            user_id="u1",
            conv_id="c1",
            doc_id="doc-1",
            permission_level="admin",
            scratchpad={"parent": "keep"},
        )

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=parent,
            max_steps=3,
        ))

        self.assertTrue(result.success)
        call = manager.calls[0]
        self.assertEqual(call["request"].permission_level, "readonly")
        self.assertEqual(call["request"].doc_id, "doc-1")
        self.assertTrue(call["request"].agent_id.startswith("subagent:research:"))
        self.assertIsNot(call["request"].scratchpad, parent.scratchpad)
        self.assertEqual(parent.scratchpad, {"parent": "keep"})

    def test_middleware_can_block_allowed_tool(self):
        from agents.harness.middleware import LifecycleEvent, MiddlewarePipeline

        middleware = MiddlewarePipeline()
        middleware.register(LifecycleEvent.PRE_TOOL, lambda **kwargs: False)
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "doc_search",
                "arguments": {"query": "risk"},
            }]),
            _llm_response(text="done"),
        ])
        manager = FakeToolManager()

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=Request(message="parent", user_id="u1", conv_id="c1"),
            max_steps=3,
            middleware=middleware,
        ))

        self.assertTrue(result.success)
        self.assertEqual(manager.calls, [])
        self.assertIn("blocked", result.tool_traces[0].error)

    def test_safe_tool_result_uses_subagent_scratchpad(self):
        import mcp.tool_manager as tool_manager_module

        old_max = tool_manager_module.MAX_TOOL_RESULT_CHARS
        old_preview = tool_manager_module.TOOL_RESULT_PREVIEW_CHARS
        tool_manager_module.MAX_TOOL_RESULT_CHARS = 12
        tool_manager_module.TOOL_RESULT_PREVIEW_CHARS = 8
        try:
            client = FakeClient([
                _llm_response(tool_calls=[{
                    "id": "call_1",
                    "name": "doc_search",
                    "arguments": {"query": "long"},
                }]),
                _llm_response(text="done"),
            ])
            manager = FakeToolManager(data={"long": "x" * 80})
            parent = Request(message="parent", user_id="u1", conv_id="c1")

            result = asyncio.run(spawn_subagent(
                client=client,
                model="test-model",
                tool_manager=manager,
                task="search",
                parent_request=parent,
                max_steps=3,
            ))
        finally:
            tool_manager_module.MAX_TOOL_RESULT_CHARS = old_max
            tool_manager_module.TOOL_RESULT_PREVIEW_CHARS = old_preview

        sub_request = manager.calls[0]["request"]
        self.assertTrue(result.success)
        self.assertTrue(any(key.startswith("tool_result_overflow_doc_search") for key in sub_request.scratchpad))
        self.assertEqual(parent.scratchpad, {})

    def test_parent_read_cache_hit_skips_tool_manager(self):
        params = {"query": "risk"}
        parent = Request(message="parent", user_id="u1", conv_id="c1", scratchpad={
            SUBAGENT_PARENT_CACHE_KEY: {
                _cache_key("doc_search", params): {
                    "tool_name": "doc_search",
                    "params": params,
                    "data": {"hit": "cached-risk"},
                    "success": True,
                }
            }
        })
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "doc_search",
                "arguments": params,
            }]),
            _llm_response(text="done"),
        ])
        manager = FakeToolManager(data={"hit": "live"})

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=parent,
            max_steps=3,
        ))

        self.assertTrue(result.success)
        self.assertEqual(manager.calls, [])
        self.assertTrue(result.tool_traces[0].cached)
        self.assertIn("cached-risk", result.tool_traces[0].observation)

    def test_parent_cache_sync_is_opt_in_and_limited(self):
        client = FakeClient([
            _llm_response(tool_calls=[
                {"id": "call_1", "name": "doc_search", "arguments": {"query": "first"}},
                {"id": "call_2", "name": "doc_search", "arguments": {"query": "second"}},
            ]),
            _llm_response(text="done"),
        ])
        manager = FakeToolManager(data={"hit": "live"})
        parent = Request(message="parent", user_id="u1", conv_id="c1", scratchpad={})

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=parent,
            max_steps=3,
            sync_parent_cache=True,
            cache_max_entries=1,
        ))

        self.assertTrue(result.success)
        cache = parent.scratchpad[SUBAGENT_PARENT_CACHE_KEY]
        self.assertEqual(len(cache), 1)
        self.assertIn(_cache_key("doc_search", {"query": "second"}), cache)

    def test_max_steps_error_code(self):
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "doc_search",
                "arguments": {"query": "risk"},
            }]),
        ])
        manager = FakeToolManager(data={"hit": "risk"})

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=Request(message="parent", user_id="u1", conv_id="c1"),
            max_steps=1,
        ))

        self.assertFalse(result.success)
        self.assertEqual(result.error, "max_steps")

    def test_all_tools_failed_error_code(self):
        client = FakeClient([
            _llm_response(tool_calls=[{
                "id": "call_1",
                "name": "doc_search",
                "arguments": {"query": "risk"},
            }]),
        ])
        manager = FakeToolManager(success=False, error="backend_down")

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=Request(message="parent", user_id="u1", conv_id="c1"),
            max_steps=1,
        ))

        self.assertFalse(result.success)
        self.assertEqual(result.error, "all_tools_failed")

    def test_llm_error_code(self):
        client = FakeClient([RuntimeError("provider unavailable")])
        manager = FakeToolManager()

        result = asyncio.run(spawn_subagent(
            client=client,
            model="test-model",
            tool_manager=manager,
            task="search",
            parent_request=Request(message="parent", user_id="u1", conv_id="c1"),
            max_steps=1,
        ))

        self.assertFalse(result.success)
        self.assertEqual(result.error, "llm_error")


class TestAgentToolIsolation(unittest.TestCase):
    def _fake_agent(self, agent_type_value="technical"):
        agent = MagicMock()
        agent.agent_type = SimpleNamespace(value=agent_type_value)
        agent._model = "agent-model"
        agent._client = object()
        agent._tool_manager = object()
        agent.handle = AsyncMock(return_value=AgentResponse(
            agent_type=AgentType.TECHNICAL,
            content="inline",
            success=True,
        ))
        return agent

    def test_default_agent_tool_stays_inline(self):
        from agents.agent_tool import AgentTool

        agent = self._fake_agent("technical")
        tool = AgentTool(agent=agent, description="technical")
        result = asyncio.run(tool.call({"input": "analyze"}))

        self.assertTrue(result.success)
        self.assertFalse(result.isolated)
        agent.handle.assert_awaited_once()

    def test_isolated_agent_tool_uses_parent_request(self):
        from agents.agent_tool import AgentTool

        parent = Request(message="parent", user_id="u1", conv_id="c1", model="parent-model")
        context = {"_tool_context": SimpleNamespace(request=parent), "request_id": parent.request_id}
        agent = self._fake_agent("review")
        middleware = object()
        agent._middleware = middleware
        sub_result = SubagentResult(
            content="isolated",
            success=True,
            profile="review",
            agent_type="review",
            request_id="sub-1",
            steps_used=2,
        )

        with patch("agents.subagent.spawn_subagent", AsyncMock(return_value=sub_result)) as mocked:
            tool = AgentTool(agent=agent, description="review", isolated=True, subagent_profile="review")
            result = asyncio.run(tool.call({"input": "check"}, context=context))

        self.assertTrue(result.success)
        self.assertTrue(result.isolated)
        self.assertEqual(result.content, "isolated")
        self.assertEqual(result.steps_used, 2)
        self.assertEqual(mocked.await_args.kwargs["parent_request"], parent)
        self.assertEqual(mocked.await_args.kwargs["model"], "parent-model")
        self.assertIs(mocked.await_args.kwargs["middleware"], middleware)
        agent.handle.assert_not_awaited()

    def test_isolated_agent_tool_requires_runtime_deps(self):
        from agents.agent_tool import AgentTool

        agent = self._fake_agent("review")
        agent._tool_manager = None
        tool = AgentTool(agent=agent, description="review", isolated=True)
        result = asyncio.run(tool.call({"input": "check"}))

        self.assertFalse(result.success)
        self.assertEqual(result.error, "missing_tool_manager_or_client")

    def test_agent_tool_manifest_hides_target_agent(self):
        from agents.agent_tool import AgentTool

        agent = self._fake_agent("review")
        tool = AgentTool(agent=agent, description="review").to_tool()

        self.assertEqual(tool.category, "agent")
        self.assertEqual(tool.manifest.category, "agent")
        self.assertNotIn("review", tool.manifest.allowed_agents)
        self.assertIn("general", tool.manifest.allowed_agents)


class TestToolVisibilityAndRegistration(unittest.TestCase):
    def test_tool_manager_exposes_other_agent_tools_only(self):
        from agents.agent_tool import AgentTool
        from mcp.tool_manager import MCPToolManager

        manager = MCPToolManager.__new__(MCPToolManager)
        manager._tools = {}

        for agent_type in ("general", "technical", "review"):
            agent = MagicMock()
            agent.agent_type = SimpleNamespace(value=agent_type)
            manager.register(AgentTool(agent=agent, description=agent_type).to_tool())

        general_defs = manager.get_function_definitions_for_agent("general")
        general_names = {item["function"]["name"] for item in general_defs}

        self.assertNotIn("agent_general", general_names)
        self.assertIn("agent_technical", general_names)
        self.assertIn("agent_review", general_names)

    def test_orchestrator_registers_agent_tools_after_tool_manager_injection(self):
        from agents.harness import AgentHarness

        class FakeAgent:
            def __init__(self, agent_type):
                self.agent_type = agent_type
                self._agent_tools = {}
                self.injected = False

            def inject_tool_manager(self, tool_manager):
                self.injected = True

        class FakeToolManager:
            def __init__(self):
                self.registered = []

            def register(self, tool):
                self.registered.append(tool.name)

        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = None
        orch._pool = {
            AgentType.GENERAL: [FakeAgent(AgentType.GENERAL)],
            AgentType.TECHNICAL: [FakeAgent(AgentType.TECHNICAL)],
            AgentType.REVIEW: [FakeAgent(AgentType.REVIEW)],
        }
        orch._agent_tools_enabled = False
        orch._registered_agent_tools = {}
        orch._tool_manager = None

        orch.enable_agent_tools()
        manager = FakeToolManager()
        orch.inject_tool_manager(manager)

        self.assertCountEqual(manager.registered, ["agent_general", "agent_technical", "agent_review"])
        self.assertTrue(all(agent.injected for agents in orch._pool.values() for agent in agents))


class TestDAGIsolatedExecution(unittest.TestCase):
    def test_dag_executor_can_run_task_as_isolated_subagent(self):
        from agents.supervisor_agent import DAGExecutor, SubTask, TaskPlan

        orch = MagicMock()
        orch._client = object()
        orch._tool_manager = object()
        orch._model = "orch-model"
        orch._execute = AsyncMock(side_effect=AssertionError("inline path should not run"))
        plan = TaskPlan(tasks=[SubTask(id=1, agent="technical", instruction="analyze")])
        parent = Request(message="parent", user_id="u1", conv_id="c1", model="parent-model")
        sub_result = SubagentResult(
            content="isolated ok",
            success=True,
            profile="technical",
            agent_type="technical",
            request_id="sub-1",
        )

        with patch("agents.subagent.spawn_subagent", AsyncMock(return_value=sub_result)) as mocked:
            result = asyncio.run(DAGExecutor(execution_mode="isolated").execute(
                plan,
                orch,
                parent_request=parent,
            ))

        self.assertTrue(result.success)
        self.assertEqual(result.results[0].response.content, "isolated ok")
        self.assertEqual(mocked.await_args.kwargs["parent_request"], parent)
        self.assertEqual(mocked.await_args.kwargs["profile"], "technical")
        orch._execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
