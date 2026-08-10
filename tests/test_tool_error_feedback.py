"""Regression tests for structured tool error feedback (R-TRE)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.base import BaseAgent, Request
from agents.harness.middleware import LifecycleEvent, MiddlewarePipeline
from agents.pre_execution_pipeline import PreExecutionPipeline
from agents.types import AgentType
from core.llm_client import LLMResponse, LLMTextBlock
from core.tool_result_store import format_tool_observation
from mcp.structured_error import SuggestedAction, StructuredToolError
import mcp.tool_manager as tool_manager_module
from mcp.tool_manager import MCPToolManager, Tool, ToolResult


def _manager_without_pipeline() -> MCPToolManager:
    manager = MCPToolManager.__new__(MCPToolManager)
    manager._tools = {}
    manager._tool_versions = {}
    manager._cache = {}
    manager._audit_logger = None
    manager._approval_lifecycle = None
    manager._pipeline = None
    return manager


class RecoveryAgent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "test"


class RecordingToolManager:
    def __init__(self):
        self.calls = []

    async def call(self, name, params, context=None, request=None):
        self.calls.append({"name": name, "params": params, "context": context, "request": request})
        return ToolResult(success=True, data={"tool": name}, tool_name=name)


def _llm_response(text=None, tool_calls=None):
    return LLMResponse(content=[LLMTextBlock(text=text, tool_calls=tool_calls)], raw={})


class ReactRecoveryToolManager:
    def __init__(self):
        self.calls = []

    def get_function_definitions_for_agent(self, agent_type, context=None):
        return [{
            "type": "function",
            "function": {
                "name": "doc_search",
                "description": "search",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }]

    async def call(self, name, params, context=None, request=None):
        self.calls.append({"name": name, "params": params, "context": context, "request": request})
        if len(self.calls) == 1:
            err = StructuredToolError.exec_error(
                error_type="timeout",
                error_code="TOOL_TIMEOUT",
                retryable=True,
                suggested_action=SuggestedAction.RETRY,
            )
            return ToolResult(
                success=False,
                data=None,
                tool_name=name,
                error="执行超时",
                structured_error=err,
            )
        return ToolResult(success=True, data={"results": [{"content": "recovered"}]}, tool_name=name)


def test_format_tool_observation_prefers_structured_error():
    err = StructuredToolError.exec_error(
        error_type="timeout",
        error_code="TOOL_TIMEOUT",
        retryable=True,
        suggested_action=SuggestedAction.RETRY,
        retry_attempted=1,
        retry_exhausted=True,
        detail="timeout_s=1",
    )
    result = ToolResult(
        success=False,
        data=None,
        tool_name="doc_search",
        error="执行超时",
        structured_error=err,
    )

    formatted = format_tool_observation(result, tool_name="doc_search", tool_call_id="call-1")

    assert "[工具状态: 失败]" in formatted.content
    assert "错误码: TOOL_TIMEOUT" in formatted.content
    assert formatted.trace_data["error_code"] == "TOOL_TIMEOUT"
    assert formatted.trace_data["suggested_action"] == "retry"
    assert formatted.trace_data["tool_name"] == "doc_search"


def test_format_tool_observation_keeps_legacy_error_fallback():
    result = ToolResult(
        success=False,
        data=None,
        tool_name="legacy_tool",
        error="plain failure",
    )

    formatted = format_tool_observation(result, tool_name="legacy_tool", tool_call_id="call-1")

    assert formatted.content == "[工具调用失败] plain failure"
    assert formatted.trace_data == {
        "success": False,
        "error": "plain failure",
        "tool_name": "legacy_tool",
    }


def test_structured_error_metric_and_log_are_emitted(monkeypatch, caplog):
    class FakeCounter:
        def __init__(self):
            self.labels_seen = None
            self.count = 0

        def labels(self, **kwargs):
            self.labels_seen = kwargs
            return self

        def inc(self):
            self.count += 1

    counter = FakeCounter()
    monkeypatch.setattr(tool_manager_module, "_tool_errors_total", counter)
    err = StructuredToolError.exec_error(
        error_type="timeout",
        error_code="TOOL_TIMEOUT",
        retryable=True,
        suggested_action=SuggestedAction.RETRY,
        detail="timeout_s=1",
    )

    with caplog.at_level("ERROR", logger="mcp.tool_manager"):
        tool_manager_module._record_structured_tool_error(err, "doc_search")

    assert counter.labels_seen == {
        "error_code": "TOOL_TIMEOUT",
        "tool_name": "doc_search",
        "phase": "execution",
    }
    assert counter.count == 1
    assert "tool.error phase=execution" in caplog.text
    assert "error_code=TOOL_TIMEOUT" in caplog.text


@pytest.mark.asyncio
async def test_fallback_missing_handler_returns_structured_error():
    manager = _manager_without_pipeline()
    tool = Tool(
        name="doc_search",
        description="search",
        handler=lambda params, context: {"ok": True},
        schema={"type": "object", "properties": {}},
    )

    result = await manager._fallback_result(tool, {}, {}, "primary failed")

    assert result.success is False
    assert result.structured_error is not None
    assert result.structured_error.error_code == "TOOL_FALLBACK_UNAVAILABLE"
    assert result.structured_error.suggested_action == SuggestedAction.ASK_USER


@pytest.mark.asyncio
async def test_fallback_exception_returns_structured_error_and_injects_manager():
    manager = _manager_without_pipeline()
    seen_context = {}

    def broken_fallback(params, context, error):
        seen_context.update(context or {})
        raise RuntimeError("draft path unavailable")

    tool = Tool(
        name="write_document",
        description="write",
        handler=lambda params, context: {"ok": True},
        schema={"type": "object", "properties": {}},
        fallback=broken_fallback,
    )
    context = {}

    result = await manager._fallback_result(tool, {"content": "x"}, context, "primary failed")

    assert seen_context["_tool_manager"] is manager
    assert context["_tool_manager"] is manager
    assert result.success is False
    assert result.structured_error is not None
    assert result.structured_error.error_code == "TOOL_DEGRADED_FAILED"
    assert result.structured_error.suggested_action == SuggestedAction.ASK_USER


@pytest.mark.asyncio
async def test_call_timeout_returns_structured_error(monkeypatch):
    monkeypatch.setenv("TOOL_PARAM_CLARIFY_ENABLED", "0")
    manager = _manager_without_pipeline()

    async def slow_handler(params, context):
        await asyncio.sleep(0.05)
        return {"ok": True}

    manager.register(Tool(
        name="slow_tool",
        description="slow",
        handler=slow_handler,
        schema={"type": "object", "properties": {}, "additionalProperties": True},
        timeout_s=0.001,
    ))

    result = await manager.call("slow_tool", {}, context={"user_id": "u", "conv_id": "c"})

    assert result.success is False
    assert result.structured_error is not None
    assert result.structured_error.error_code == "TOOL_TIMEOUT"
    assert result.structured_error.retryable is True
    assert result.structured_error.retry_exhausted is True


@pytest.mark.asyncio
async def test_pre_execution_pipeline_policy_denial_has_structured_error():
    class DenyingManager:
        _tools = {}

        def is_tool_allowed(self, name, *, context=None, agent_type=None):
            return False

    pipeline = PreExecutionPipeline(tool_manager=DenyingManager())

    decision = await pipeline.evaluate("blocked_tool", {}, {"agent_type": "general"})

    assert decision.allowed is False
    assert decision.pipeline_layer == "policy"
    assert decision.structured_error is not None
    assert decision.structured_error.error_code == "POLICY_DENIED"
    assert decision.structured_error.suggested_action == SuggestedAction.ABORT


@pytest.mark.asyncio
async def test_pre_execution_pipeline_middleware_block_has_structured_error():
    class AllowingManager:
        _tools = {}

        def is_tool_allowed(self, name, *, context=None, agent_type=None):
            return True

        def _requires_runtime_approval(self, tool, manifest, context):
            return False

    async def block_tool(**kwargs):
        assert kwargs["tool_name"] == "hooked_tool"
        return SimpleNamespace(allowed=False, denied_reason="blocked by test middleware")

    middleware = MiddlewarePipeline()
    middleware.register(LifecycleEvent.PRE_TOOL, block_tool)
    pipeline = PreExecutionPipeline(tool_manager=AllowingManager(), middleware=middleware)

    decision = await pipeline.evaluate("hooked_tool", {}, {"agent_type": "general"})

    assert decision.allowed is False
    assert decision.pipeline_layer == "middleware"
    assert decision.structured_error is not None
    assert decision.structured_error.error_code == "MIDDLEWARE_BLOCKED"
    assert decision.structured_error.suggested_action == SuggestedAction.ABORT


@pytest.mark.asyncio
async def test_auto_recover_retry_calls_original_tool(monkeypatch):
    monkeypatch.setenv("TOOL_AUTO_RECOVER_ENABLED", "1")
    agent = RecoveryAgent.__new__(RecoveryAgent)
    manager = RecordingToolManager()
    agent._tool_manager = manager
    agent._active_skill_ctx = None
    err = StructuredToolError.exec_error(
        error_type="timeout",
        error_code="TOOL_TIMEOUT",
        retryable=True,
        suggested_action=SuggestedAction.RETRY,
    )
    req = Request(message="go", user_id="u", conv_id="c")

    result = await agent._auto_recover_from_tool_error(
        "doc_search",
        {"query": "x"},
        err,
        req,
        step_index=1,
        available_tools=["doc_search"],
    )

    assert result.success is True
    assert manager.calls[0]["name"] == "doc_search"
    assert manager.calls[0]["context"]["available_tools"] == ["doc_search"]
    assert agent._auto_recover_used is True


@pytest.mark.asyncio
async def test_auto_recover_switch_tool_calls_first_fallback(monkeypatch):
    monkeypatch.setenv("TOOL_AUTO_RECOVER_ENABLED", "1")
    agent = RecoveryAgent.__new__(RecoveryAgent)
    manager = RecordingToolManager()
    agent._tool_manager = manager
    agent._active_skill_ctx = None
    err = StructuredToolError.exec_error(
        error_type="empty_result",
        error_code="TOOL_EMPTY_RESULT",
        retryable=False,
        suggested_action=SuggestedAction.SWITCH_TOOL,
        fallback_tools=["doc_search"],
    )
    req = Request(message="go", user_id="u", conv_id="c")

    result = await agent._auto_recover_from_tool_error(
        "knowledge_search",
        {"query": "x"},
        err,
        req,
        step_index=1,
        available_tools=["knowledge_search", "doc_search"],
    )

    assert result.success is True
    assert manager.calls[0]["name"] == "doc_search"


@pytest.mark.asyncio
async def test_auto_recover_disabled_skips_tool_call(monkeypatch):
    monkeypatch.setenv("TOOL_AUTO_RECOVER_ENABLED", "0")
    agent = RecoveryAgent.__new__(RecoveryAgent)
    manager = RecordingToolManager()
    agent._tool_manager = manager
    agent._active_skill_ctx = None
    err = StructuredToolError.exec_error(
        error_type="timeout",
        error_code="TOOL_TIMEOUT",
        retryable=True,
        suggested_action=SuggestedAction.RETRY,
    )

    result = await agent._auto_recover_from_tool_error(
        "doc_search",
        {"query": "x"},
        err,
        Request(message="go", user_id="u", conv_id="c"),
        step_index=1,
        available_tools=["doc_search"],
    )

    assert result is None
    assert manager.calls == []


@pytest.mark.asyncio
async def test_auto_recover_runs_once_per_step(monkeypatch):
    monkeypatch.setenv("TOOL_AUTO_RECOVER_ENABLED", "1")
    agent = RecoveryAgent.__new__(RecoveryAgent)
    manager = RecordingToolManager()
    agent._tool_manager = manager
    agent._active_skill_ctx = None
    agent._auto_recover_used = True
    err = StructuredToolError.exec_error(
        error_type="timeout",
        error_code="TOOL_TIMEOUT",
        retryable=True,
        suggested_action=SuggestedAction.RETRY,
    )

    result = await agent._auto_recover_from_tool_error(
        "doc_search",
        {"query": "x"},
        err,
        Request(message="go", user_id="u", conv_id="c"),
        step_index=1,
        available_tools=["doc_search"],
    )

    assert result is None
    assert manager.calls == []


@pytest.mark.asyncio
async def test_react_loop_auto_recover_records_recovery_action(monkeypatch):
    monkeypatch.setenv("TOOL_AUTO_RECOVER_ENABLED", "1")
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=[
        _llm_response(tool_calls=[{"id": "call-1", "name": "doc_search", "arguments": {"query": "x"}}]),
        _llm_response(text="done"),
    ])))
    manager = ReactRecoveryToolManager()
    agent = RecoveryAgent(client=client, model="test")
    agent.inject_tool_manager(manager)

    result = await agent._handle_react(Request(message="go", user_id="u", conv_id="c"))

    assert result.success is True
    assert len(manager.calls) == 2
    assert result.react_traces[0].success is True
    assert result.react_traces[0].recovery_action == "retry"
    assert "recovered" in result.react_traces[0].observation
