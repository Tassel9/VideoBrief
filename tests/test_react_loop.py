"""Phase 1: ReAct 循环单元测试。

测试内容：
  - ReAct 循环终止条件（content、tool_calls、max_steps）
  - 降级链触发逻辑（FunctionCallingNotSupportedError → planner → direct）
  - _format_tool_result() 格式化
  - _build_user_message() 消息构建
  - _manage_message_window() 窗口管理
  - BaseAgent.inject_tool_manager() 工具注入
  - AgentResponse.react_traces 透传
"""
import json
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from agents.base import (
    BaseAgent, AgentResponse, AgentStats, Request,
    FunctionCallingNotSupportedError,
)
from agents.types import AgentType, TerminationReason


# ── Fixtures ──────────────────────────────────────────────────────────────────

class _MockLLMClient:
    """Mock AsyncLLMClient for unit testing."""
    def __init__(self):
        self.messages = _MockMessages()


class _MockMessages:
    """Mock AsyncLLMMessages."""
    def __init__(self):
        self.create = AsyncMock()


class FakeToolManager:
    """Fake MCPToolManager for unit testing."""
    def __init__(self, tools=None):
        self._tools = tools or {}

    def get_function_definitions(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"Tool {name}",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in self._tools
        ]

    def get_function_definitions_for_agent(self, agent_type):
        # Simple: return all tools for any agent type
        return self.get_function_definitions()

    async def call(self, name, params, context=None, **kwargs):
        # Return a simple result
        class FakeResult:
            success = True
            data = {"result": f"Result from {name}"}
            cached = False
            latency_ms = 10.0
        return FakeResult()


# ── _format_tool_result ───────────────────────────────────────────────────────

class TestFormatToolResult:
    """测试工具结果格式化。"""

    def test_successful_result(self):
        """成功结果格式化。"""
        class Result:
            success = True
            data = {"key": "value"}
            cached = False

        text = BaseAgent._format_tool_result(Result())
        assert '"key"' in text
        assert '"value"' in text

    def test_failed_result(self):
        """失败结果格式化。"""
        class Result:
            success = False
            error = "Something went wrong"

        text = BaseAgent._format_tool_result(Result())
        assert "[工具调用失败]" in text
        assert "Something went wrong" in text

    def test_cached_result(self):
        """缓存命中结果带 [cached] 前缀。"""
        class Result:
            success = True
            data = {"x": 1}
            cached = True

        text = BaseAgent._format_tool_result(Result())
        assert text.startswith("[cached] ")

    def test_empty_result(self):
        """空 data 返回提示。"""
        class Result:
            success = True
            data = None

        text = BaseAgent._format_tool_result(Result())
        assert text == "[工具返回空结果]"

    def test_long_result_truncation(self):
        """长结果截断到 2000 字符。"""
        class Result:
            success = True
            data = {"text": "A" * 5000}
            cached = False

        text = BaseAgent._format_tool_result(Result())
        assert "... (截断" in text

    def test_string_result_is_not_json_encoded_or_truncated(self):
        """字符串工具结果直出，供 load_skill 返回完整 Markdown。"""
        class Result:
            success = True
            data = "# Skill\n" + "A" * 2500
            cached = False

        text = BaseAgent._format_tool_result(Result())
        assert text.startswith("# Skill")
        assert "\\n" not in text
        assert "... (截断" not in text
        assert len(text) > 2500


# ── _build_user_message ───────────────────────────────────────────────────────

class TestBuildUserMessage:
    """测试用户消息构建。"""

    def test_message_with_context(self):
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test prompt"

        agent = FakeAgent(client=_MockLLMClient(), model="test")
        req = Request(
            message="Hello",
            user_id="u1",
            conv_id="c1",
            context="Memory context here",
        )
        msg = agent._build_user_message(req)
        assert "[背景信息]" in msg
        assert "Memory context here" in msg
        assert "Hello" in msg

    def test_message_without_context(self):
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test prompt"

        agent = FakeAgent(client=_MockLLMClient(), model="test")
        req = Request(message="Hello", user_id="u1", conv_id="c1")
        msg = agent._build_user_message(req)
        assert msg == "Hello"
        assert "[背景信息]" not in msg


# ── _manage_message_window ────────────────────────────────────────────────────

class TestManageMessageWindow:
    """测试消息窗口管理。"""

    def test_no_truncation_when_under_limit(self):
        """消息数在限制内时不截断。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"
        agent = FakeAgent(client=_MockLLMClient(), model="test")

        messages = [
            {"role": "user", "content": "msg1"},
            {"role": "assistant", "content": "msg2"},
            {"role": "tool", "content": "msg3", "tool_call_id": "1"},
            {"role": "assistant", "content": "msg4"},
        ]
        original_len = len(messages)
        asyncio.run(agent._manage_message_window(messages, max_messages=6))
        assert len(messages) == original_len

    def test_no_legacy_truncation_at_eight_messages(self):
        """旧 max_messages=6 不再导致 8 条消息被裸切片。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"
        agent = FakeAgent(client=_MockLLMClient(), model="test")

        messages = [
            {"role": "user", "content": "msg1"},
            {"role": "assistant", "content": "msg2", "tool_calls": []},
            {"role": "tool", "content": "msg3", "tool_call_id": "1"},
            {"role": "assistant", "content": "msg4", "tool_calls": []},
            {"role": "tool", "content": "msg5", "tool_call_id": "2"},
            {"role": "assistant", "content": "msg6", "tool_calls": []},
            {"role": "tool", "content": "msg7", "tool_call_id": "3"},
            {"role": "assistant", "content": "msg8"},
        ]
        asyncio.run(agent._manage_message_window(messages, max_messages=6))
        assert len(messages) == 8
        assert not any("[已省略" in str(m.get("content", "")) for m in messages)

    def test_micro_compaction_skips_load_skill_tool_message(self, monkeypatch):
        """load_skill observation 保留完整内容，不被工具结果微压缩截断。"""
        from agents.context_compactor import ContextCompactor

        monkeypatch.setenv("MICRO_COMPACT_KEEP_RECENT", "0")
        load_skill_content = "# Skill\n" + "A" * 3000
        search_content = "B" * 3000
        messages = [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "call_skill", "function": {"name": "load_skill"}},
                    {"id": "call_search", "function": {"name": "doc_search"}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_skill", "content": load_skill_content},
            {"role": "tool", "tool_call_id": "call_search", "content": search_content},
        ]

        ContextCompactor._micro_compact_tool_results(messages)

        assert messages[1]["content"] == load_skill_content
        assert "早期工具结果已压缩" in messages[2]["content"]


# ── inject_tool_manager ───────────────────────────────────────────────────────

class TestInjectToolManager:
    """测试工具管理器注入。"""

    def test_inject_with_agent_filtering(self):
        """注入时按 Agent 类型过滤工具。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        agent = FakeAgent(client=_MockLLMClient(), model="test")
        mgr = FakeToolManager(tools={"doc_search", "doc_summarize"})

        agent.inject_tool_manager(mgr)
        assert agent._tool_manager is mgr
        assert len(agent._available_tools) == 2

    def test_no_tools_available_initially(self):
        """未注入时 _available_tools 为空。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        agent = FakeAgent(client=_MockLLMClient(), model="test")
        assert agent._available_tools == []
        assert agent._tool_manager is None


# ── handle() routing ──────────────────────────────────────────────────────────

class TestHandleRouting:
    """测试 handle() 入口路由逻辑。"""

    @pytest.mark.asyncio
    async def test_handle_direct_when_no_tools(self):
        """无工具时走 _handle_direct 路径。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        req = Request(message="Hi", user_id="u1", conv_id="c1")

        # Mock LLM 响应
        from core.llm_client import LLMResponse, LLMTextBlock
        client.messages.create.return_value = LLMResponse(
            content=[LLMTextBlock(text="Hello there!")],
            raw={},
        )

        resp = await agent.handle(req)
        assert resp.success is True
        assert resp.content == "Hello there!"
        assert resp.react_traces is None  # Direct 路径无 react_traces

    @pytest.mark.asyncio
    async def test_handle_react_when_tools_available(self):
        """有工具时走 ReAct 路径。"""
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        mgr = FakeToolManager(tools={"doc_search"})
        agent.inject_tool_manager(mgr)

        req = Request(message="Search for docs", user_id="u1", conv_id="c1")

        # 第一次调用：LLM 返回 tool_calls
        from core.llm_client import LLMResponse, LLMTextBlock
        call1 = LLMResponse(
            content=[LLMTextBlock(
                text="Let me search.",
                tool_calls=[{
                    "id": "call_1",
                    "name": "doc_search",
                    "arguments": {"query": "test"},
                }],
            )],
            raw={},
            usage={"input_tokens": 10, "output_tokens": 20},
        )
        # 第二次调用：LLM 返回最终答案
        call2 = LLMResponse(
            content=[LLMTextBlock(text="Here are the results.")],
            raw={},
            usage={"input_tokens": 30, "output_tokens": 15},
        )
        client.messages.create.side_effect = [call1, call2]

        resp = await agent.handle(req)
        assert resp.success is True
        assert "Here are the results" in resp.content
        assert resp.react_traces is not None
        assert len(resp.react_traces) == 2  # 1 tool_call + 1 final_answer

    @pytest.mark.asyncio
    async def test_sufficient_table_result_forces_single_terminal_generation(self):
        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        class TableToolManager(FakeToolManager):
            async def call(self, name, params, context=None, **kwargs):
                class FakeResult:
                    success = True
                    data = {
                        "answerability": "sufficient",
                        "aggregates": {"Amount": {"value": 200}},
                        "evidence": [{"sheet": "Sales", "cell_range": "B2:B3"}],
                    }
                    cached = False
                    latency_ms = 10.0
                return FakeResult()

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        agent.inject_tool_manager(TableToolManager(tools={"doc_table_query"}))
        req = Request(message="please inspect", user_id="u1", conv_id="c1")
        from core.llm_client import LLMResponse, LLMTextBlock
        client.messages.create.side_effect = [
            LLMResponse(content=[LLMTextBlock(
                text="query workbook",
                tool_calls=[{
                    "id": "table-1", "name": "doc_table_query",
                    "arguments": {"query": "sum Amount", "doc_id": "doc-1"},
                }],
            )], raw={}),
            # Even a provider that attempts another tool call cannot continue,
            # because the terminal call is made with tools=[].
            LLMResponse(content=[LLMTextBlock(
                text="The total is 200 (Sales!B2:B3).",
                tool_calls=[{
                    "id": "table-2", "name": "doc_table_query",
                    "arguments": {"query": "sum Amount", "doc_id": "doc-1"},
                }],
            )], raw={}),
        ]

        response = await agent.handle(req)

        assert response.content == "The total is 200 (Sales!B2:B3)."
        assert client.messages.create.await_count == 2
        assert client.messages.create.await_args_list[1].kwargs["tools"] == []

    @pytest.mark.asyncio
    async def test_dead_loop_with_successful_evidence_forces_grounded_answer(self, monkeypatch):
        monkeypatch.setenv("DEAD_LOOP_DETECTION_ENABLED", "1")
        monkeypatch.setenv("DEAD_LOOP_SAME_PARAMS_THRESHOLD", "2")

        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager(tools={"doc_search"}))
        req = Request(message="责任部门负责哪个区域？", user_id="u1", conv_id="c1")
        from core.llm_client import LLMResponse, LLMTextBlock

        def tool_call(call_id):
            return LLMResponse(content=[LLMTextBlock(
                text="search",
                tool_calls=[{
                    "id": call_id,
                    "name": "doc_search",
                    "arguments": {"query": "责任部门 区域"},
                }],
            )], raw={})

        client.messages.create.side_effect = [
            tool_call("call-1"),
            tool_call("call-2"),
            LLMResponse(content=[LLMTextBlock(text="供应链中心负责华南。")], raw={}),
        ]

        response = await agent.handle(req)

        assert response.content == "供应链中心负责华南。"
        assert response.termination_reason == TerminationReason.REPETITION_DETECTED
        assert "重复执行" not in response.content
        assert client.messages.create.await_args_list[-1].kwargs["tools"] == []

    @pytest.mark.asyncio
    async def test_disabled_dead_loop_detector_does_not_intercept(self, monkeypatch):
        monkeypatch.setenv("DEAD_LOOP_DETECTION_ENABLED", "0")
        monkeypatch.setenv("DEAD_LOOP_SAME_PARAMS_THRESHOLD", "2")

        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        agent.inject_tool_manager(FakeToolManager(tools={"doc_search"}))
        req = Request(message="search", user_id="u1", conv_id="c1")
        from core.llm_client import LLMResponse, LLMTextBlock
        repeated = [
            LLMResponse(content=[LLMTextBlock(
                text="search",
                tool_calls=[{
                    "id": f"call-{index}",
                    "name": "doc_search",
                    "arguments": {"query": "same"},
                }],
            )], raw={})
            for index in (1, 2)
        ]
        client.messages.create.side_effect = [
            *repeated,
            LLMResponse(content=[LLMTextBlock(text="normal final answer")], raw={}),
        ]

        response = await agent.handle(req)

        assert response.content == "normal final answer"
        assert response.termination_reason == TerminationReason.TASK_COMPLETED
        assert client.messages.create.await_args_list[-1].kwargs["tools"]

    @pytest.mark.asyncio
    async def test_react_reaches_max_steps(self, monkeypatch):
        """ReAct 达到最大步数时强制终止。"""
        monkeypatch.setenv("DEAD_LOOP_DETECTION_ENABLED", "0")

        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        agent._max_react_steps = 2  # 缩小步数以测试
        mgr = FakeToolManager(tools={"doc_search"})
        agent.inject_tool_manager(mgr)

        req = Request(message="Search", user_id="u1", conv_id="c1")

        from core.llm_client import LLMResponse, LLMTextBlock
        # 总是返回 tool_calls（永不输出 final answer）
        tool_call_resp = LLMResponse(
            content=[LLMTextBlock(
                text="Still searching...",
                tool_calls=[{
                    "id": "call_1",
                    "name": "doc_search",
                    "arguments": {"query": "x"},
                }],
            )],
            raw={},
            usage={"input_tokens": 10, "output_tokens": 10},
        )
        client.messages.create.side_effect = [tool_call_resp, tool_call_resp]

        resp = await agent.handle(req)
        assert "处理超时" in resp.content

    @pytest.mark.asyncio
    async def test_compact_control_tool_does_not_call_tool_manager(self, monkeypatch):
        """compact 是 BaseAgent 控制工具，不走普通 ToolManager。"""
        monkeypatch.setenv("REACT_COMPACT_TOOL_ENABLED", "1")

        class FakeAgent(BaseAgent):
            agent_type = AgentType.GENERAL
            system_prompt = "Test"

        class CountingToolManager(FakeToolManager):
            def __init__(self):
                super().__init__(tools={"doc_search"})
                self.calls = []

            async def call(self, name, params, context=None, **kwargs):
                self.calls.append(name)
                return await super().call(name, params, context=context, **kwargs)

        client = _MockLLMClient()
        agent = FakeAgent(client=client, model="test")
        agent._max_react_steps = 2
        mgr = CountingToolManager()
        agent.inject_tool_manager(mgr)
        req = Request(message="compact", user_id="u1", conv_id="c1")

        from core.llm_client import LLMResponse, LLMTextBlock
        client.messages.create.side_effect = [
            LLMResponse(content=[LLMTextBlock(
                text="I will compact.",
                tool_calls=[{
                    "id": "call_compact",
                    "name": "compact",
                    "arguments": {"focus": "current task"},
                }],
            )], raw={}),
            LLMResponse(content=[LLMTextBlock(text="summary")], raw={}),
            LLMResponse(content=[LLMTextBlock(text="done")], raw={}),
        ]

        tools = agent._tools_for_request(req)
        assert "compact" in [tool["function"]["name"] for tool in tools]

        resp = await agent.handle(req)
        assert resp.success is True
        assert resp.content == "done"
        assert mgr.calls == []


# ── FunctionCallingNotSupportedError ──────────────────────────────────────────

class TestFallbackChain:
    """测试降级链。"""

    def test_exception_is_catchable(self):
        """FunctionCallingNotSupportedError 可被捕获。"""
        with pytest.raises(FunctionCallingNotSupportedError):
            raise FunctionCallingNotSupportedError("FC not supported")


# ── AgentResponse.react_traces ────────────────────────────────────────────────

class TestAgentResponseReactTraces:
    """测试 AgentResponse.react_traces 字段。"""

    def test_default_none(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="Test",
            success=True,
        )
        assert resp.react_traces is None

    def test_with_traces(self):
        traces = [{"step": 1, "tool": "doc_search"}]
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="Test",
            success=True,
            react_traces=traces,
        )
        assert resp.react_traces == traces
