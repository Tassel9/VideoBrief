import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agents.base import BaseAgent, Request
from agents.harness import AgentHarness
from agents.harness.middleware import LifecycleEvent, MiddlewarePipeline
from agents.permission import PermissionGate, PermissionResult
from agents.harness.permission_middleware import create_file_permission_middleware
from agents.types import AgentType
from core.llm_client import LLMResponse, LLMTextBlock
from mcp.tool_manager import ToolResult
from mcp.tool_spec import ToolSpec, register_tools


def _response(text=None, tool_calls=None):
    return LLMResponse(content=[LLMTextBlock(text=text, tool_calls=tool_calls)], raw={})


class FakeBaseAgent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "test"


class FakeToolManager:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or ToolResult(success=True, data={"ok": True}, tool_name="test_tool")

    def get_function_definitions_for_agent(self, agent_type, context=None):
        return [{
            "type": "function",
            "function": {
                "name": "test_tool",
                "description": "test",
                "parameters": {"type": "object", "properties": {}},
            },
        }]

    async def call(self, name, params, context=None, request=None):
        self.calls.append({"name": name, "params": params, "context": context, "request": request})
        return self.result


class MiddlewarePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_supports_async_handlers_and_event_semantics(self):
        middleware = MiddlewarePipeline()

        async def inject_one(**kwargs):
            return "one"

        def inject_two(**kwargs):
            return "two"

        middleware.register(LifecycleEvent.ON_RUN_START, inject_one)
        middleware.register(LifecycleEvent.ON_RUN_START, inject_two)

        injected = await middleware.dispatch(LifecycleEvent.ON_RUN_START, request=object())
        self.assertEqual(injected, "one\n\ntwo")

        middleware.register(LifecycleEvent.PRE_FINALIZE, lambda **kwargs: None)
        middleware.register(LifecycleEvent.PRE_FINALIZE, lambda **kwargs: "continue")
        self.assertEqual(await middleware.dispatch(LifecycleEvent.PRE_FINALIZE), "continue")

        async def deny(**kwargs):
            return PermissionResult(allowed=False, denied_reason="denied")

        middleware.register(LifecycleEvent.PRE_TOOL, deny)
        denied = await middleware.dispatch(LifecycleEvent.PRE_TOOL, tool_name="x", params={})
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.denied_reason, "denied")


class BaseAgentMiddlewareIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_before_tool_call_blocks_without_calling_tool_manager(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=[
            _response(tool_calls=[{"id": "call-1", "name": "test_tool", "arguments": {"x": 1}}]),
            _response(text="done"),
        ])))
        manager = FakeToolManager()
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(manager)

        async def permission_middleware(**kwargs):
            return PermissionResult(
                allowed=False,
                denied_reason="需要审批",
                requires_approval=True,
                approval_message="需要审批",
                approval_id="ap-1",
                approval_status="pending",
            )

        agent._middleware.register(LifecycleEvent.PRE_TOOL, permission_middleware)

        result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

        self.assertTrue(result.success)
        self.assertEqual(manager.calls, [])
        self.assertEqual(result.react_traces[0].tool_name, "test_tool")
        self.assertFalse(result.react_traces[0].success)
        self.assertEqual(result.react_traces[0].result_data["approval_id"], "ap-1")
        self.assertEqual(result.react_traces[0].result_data["approval_status"], "pending")

    async def test_post_tool_and_run_end_middleware_fire_on_success(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=[
            _response(tool_calls=[{"id": "call-1", "name": "test_tool", "arguments": {"x": 1}}]),
            _response(text="done"),
        ])))
        manager = FakeToolManager(ToolResult(success=True, data={"value": 1}, tool_name="test_tool"))
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(manager)
        events = []

        agent._middleware.register(LifecycleEvent.POST_TOOL, lambda tool_name, **kwargs: events.append(("after_tool", tool_name)))
        agent._middleware.register(LifecycleEvent.ON_RUN_END, lambda result, **kwargs: events.append(("after_agent", result.content)))

        result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

        self.assertTrue(result.success)
        self.assertEqual(manager.calls[0]["name"], "test_tool")
        self.assertIn(("after_tool", "test_tool"), events)
        self.assertIn(("after_agent", "done"), events)

    async def test_before_agent_stop_can_continue_once(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=[
            _response(text="first"),
            _response(text="second"),
        ])))
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager())
        calls = {"count": 0}

        def stop_hook(**kwargs):
            calls["count"] += 1
            return "continue once" if calls["count"] == 1 else None

        agent._middleware.register(LifecycleEvent.PRE_FINALIZE, stop_hook)

        result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

        self.assertEqual(result.content, "second")
        self.assertEqual(client.messages.create.await_count, 2)

    async def test_before_agent_execute_injects_context_into_first_llm_call(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=_response(text="done"))))
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager())
        agent._middleware.register(LifecycleEvent.ON_RUN_START, lambda **kwargs: "injected context")

        result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

        self.assertTrue(result.success)
        first_call_messages = client.messages.create.await_args.kwargs["messages"]
        self.assertTrue(first_call_messages[0]["content"].startswith("injected context\n\ngo"))

    async def test_context_and_model_lifecycle_events_wrap_real_model_boundary(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=_response(text="done"))))
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager())
        events = []

        agent._middleware.register(
            LifecycleEvent.PRE_CONTEXT,
            lambda **kwargs: events.append(("pre_context", kwargs["message_count"])),
        )
        agent._middleware.register(
            LifecycleEvent.PRE_MODEL,
            lambda **kwargs: events.append(("pre_model", kwargs["model"])),
        )
        agent._middleware.register(
            LifecycleEvent.POST_MODEL,
            lambda **kwargs: events.append(("post_model", kwargs["finish_reason"])),
        )

        result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

        self.assertTrue(result.success)
        self.assertEqual(events[0], ("pre_context", 1))
        self.assertEqual(events[1], ("pre_model", "test"))
        self.assertEqual(events[2][0], "post_model")

    async def test_context_length_retry_exhaustion_returns_structured_failure(self):
        client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=[
            RuntimeError("context_length exceeded"),
            RuntimeError("context_length exceeded"),
        ])))
        agent = FakeBaseAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager())

        result = await agent.handle(Request(message="go", user_id="u", conv_id="c"))

        self.assertFalse(result.success)
        self.assertIn("context length exceeded", result.error)
        self.assertEqual(client.messages.create.await_count, 2)


class HarnessMiddlewareInjectionTests(unittest.TestCase):
    def test_register_middleware_replays_to_lazy_created_agent_without_duplicates(self):
        class FakeRegistry:
            config = SimpleNamespace(api_key="k", base_url="http://localhost", model_id="m")

            def get(self, name):
                return self.config

            def get_default(self):
                return self.config

        class MiddlewareAgent:
            def __init__(self, client, model):
                self._middleware = MiddlewarePipeline()
                self.model = model

            def inject_tool_manager(self, tool_manager):
                self.tool_manager = tool_manager

        orch = AgentHarness.__new__(AgentHarness)
        orch._model_registry = FakeRegistry()
        orch._pool = {}
        orch._agent_classes = {AgentType.GENERAL: MiddlewareAgent}
        orch._tool_manager = None

        def handler(**kwargs):
            return None

        orch.register_middleware(LifecycleEvent.PRE_TOOL, handler)
        orch.register_middleware(LifecycleEvent.PRE_TOOL, handler)
        agent = orch._get_or_create_agent(AgentType.GENERAL, "default")

        self.assertEqual(agent._middleware.handler_count, 1)


class FilePermissionMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_permission_middleware_returns_durable_pending_without_second_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = PermissionGate(output_dir=tmp)
            middleware = create_file_permission_middleware(gate)

            # 测试路径穿越防护：写入 output 目录外的文件需审批
            result = await middleware(
                "write_document",
                {"path": "../outside.txt", "content": "new"},
                request=SimpleNamespace(request_id="req", user_id="u", conv_id="c", permission_level="default"),
                context={"permission_level": "default"},
            )

            self.assertIsNotNone(result)
            self.assertFalse(result.allowed)
            self.assertTrue(result.requires_approval)
            self.assertEqual(result.approval_status, "pending")
            self.assertEqual(result.approval_id, "")
            self.assertEqual(gate.pending(), [])

    async def test_file_permission_middleware_skips_non_file_and_rejects_boolean_replay(self):
        gate = PermissionGate()
        middleware = create_file_permission_middleware(gate)

        self.assertIsNone(await middleware("knowledge_search", {"query": "x"}))
        replay = await middleware(
            "write_document",
            {"path": "x.md", "content": "x"},
            context={"approval_granted": True},
        )
        self.assertFalse(replay.allowed)
        self.assertIn("bound HITL ledger", replay.denied_reason)


class ToolSpecTests(unittest.TestCase):
    def test_tool_spec_to_tool_preserves_fields_and_registers(self):
        async def handler(params, context):
            return {"ok": True}

        spec = ToolSpec(
            description="desc",
            handler=handler,
            schema={"type": "object", "properties": {"x": {"type": "string"}}},
            category="file",
            tags=["a"],
            cache_ttl=5.0,
            timeout_s=7.0,
            supports_rerank=True,
        )
        tool = spec.to_tool("demo")

        self.assertEqual(tool.name, "demo")
        self.assertEqual(tool.description, "desc")
        self.assertEqual(tool.category, "file")
        self.assertEqual(tool.tags, ["a"])
        self.assertEqual(tool.cache_ttl, 5.0)
        self.assertEqual(tool.timeout_s, 7.0)
        self.assertTrue(tool.supports_rerank)

        class Manager:
            def __init__(self):
                self.names = []

            def register(self, tool):
                self.names.append(tool.name)

        manager = Manager()
        register_tools(manager, {"demo": spec})
        self.assertEqual(manager.names, ["demo"])


class DefaultMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_output_alert_logs_warning(self):
        from agents.harness.default_middleware import make_large_output_observer

        observer = make_large_output_observer(threshold_bytes=5)
        with self.assertLogs("agents.harness.default_middleware", level="WARNING") as logs:
            await observer("big_tool", SimpleNamespace(data="abcdef"))

        self.assertIn("tool.large_output", logs.output[0])

    async def test_context_middleware_includes_document_context(self):
        from agents.harness.default_middleware import make_context_middleware

        middleware = make_context_middleware(max_tokens=20)
        injected = await middleware("general", request=SimpleNamespace(doc_id="doc-1", file_type="md"))

        self.assertIn("doc_id=doc-1", injected)
        self.assertIn("file_type=md", injected)


if __name__ == "__main__":
    unittest.main()
