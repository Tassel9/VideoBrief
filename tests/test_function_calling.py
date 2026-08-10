"""Phase 1: Function Calling 基础设施测试。

测试内容：
  - Tool.to_function_definition() 输出格式
  - _parse_tool_response() 解析 mock 响应
  - MCPToolManager.get_function_definitions()
  - MCPToolManager.get_function_definitions_for_agent() 过滤
  - LLMResponse.from_raw() 解析 tool_calls
"""
import json
import pytest

from core.llm_client import LLMResponse, LLMTextBlock
from mcp.tool_manager import Tool, MCPToolManager
from agents.types import ToolCall


# ── Tool.to_function_definition() ────────────────────────────────────────────

class TestToolFunctionDefinition:
    """测试 Tool → Function Definition 转换。"""

    def test_basic_conversion(self):
        """基本转换：名称、描述、参数 schema 正确映射。"""
        async def handler(params, ctx):
            return {"result": "ok"}

        tool = Tool(
            name="test_tool",
            description="A test tool for unit testing",
            handler=handler,
            schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                },
                "required": ["query"],
            },
        )

        fd = tool.to_function_definition()
        assert fd["type"] == "function"
        assert fd["function"]["name"] == "test_tool"
        assert fd["function"]["description"] == "A test tool for unit testing"
        assert fd["function"]["parameters"]["type"] == "object"
        assert "query" in fd["function"]["parameters"]["properties"]

    def test_description_truncation(self):
        """描述超过 1024 字符时被截断。"""
        async def handler(params, ctx):
            return {}

        long_desc = "A" * 2000
        tool = Tool(
            name="long_desc_tool",
            description=long_desc,
            handler=handler,
            schema={},
        )

        fd = tool.to_function_definition()
        assert len(fd["function"]["description"]) <= 1024

    def test_missing_type_in_schema(self):
        """schema 缺少 type 时自动补充。"""
        async def handler(params, ctx):
            return {}

        tool = Tool(
            name="no_type_tool",
            description="Test",
            handler=handler,
            schema={"properties": {"x": {"type": "string"}}},
        )

        fd = tool.to_function_definition()
        assert fd["function"]["parameters"]["type"] == "object"

    def test_empty_schema(self):
        """空 schema 时返回合法的 JSON Schema。"""
        async def handler(params, ctx):
            return {}

        tool = Tool(
            name="empty_schema_tool",
            description="Test",
            handler=handler,
            schema={},
        )

        fd = tool.to_function_definition()
        assert fd["function"]["parameters"]["type"] == "object"
        assert "properties" in fd["function"]["parameters"]


# ── MCPToolManager.get_function_definitions() ─────────────────────────────────

class TestMCPToolManagerFunctionDefs:
    """测试 MCPToolManager 的 function definition 导出。"""

    def test_get_all_definitions(self):
        """获取所有已注册工具的 function definition。"""
        mgr = MCPToolManager(api_key="test_key", base_url="http://localhost")
        mgr._tools = {}  # 清空默认工具

        async def h(params, ctx):
            return {}

        mgr.register(Tool(name="tool_a", description="Tool A", handler=h, schema={}))
        mgr.register(Tool(name="tool_b", description="Tool B", handler=h, schema={}))

        defs = mgr.get_function_definitions()
        assert len(defs) == 2
        names = {d["function"]["name"] for d in defs}
        assert names == {"tool_a", "tool_b"}

    def test_get_filtered_definitions(self):
        """按名称过滤获取指定工具的 function definition。"""
        mgr = MCPToolManager(api_key="test_key", base_url="http://localhost")
        mgr._tools = {}

        async def h(params, ctx):
            return {}

        mgr.register(Tool(name="tool_a", description="A", handler=h, schema={}))
        mgr.register(Tool(name="tool_b", description="B", handler=h, schema={}))

        defs = mgr.get_function_definitions(names=["tool_a"])
        assert len(defs) == 1
        assert defs[0]["function"]["name"] == "tool_a"

    def test_get_definitions_for_agent(self):
        """按 Agent 类型过滤工具子集。"""
        mgr = MCPToolManager(api_key="test_key", base_url="http://localhost")
        mgr._tools = {}

        async def h(params, ctx):
            return {}

        mgr.register(Tool(name="doc_search", description="Search docs", handler=h, schema={}))
        mgr.register(Tool(name="doc_summarize", description="Summarize", handler=h, schema={}))
        mgr.register(Tool(name="doc_proofread", description="Proofread", handler=h, schema={}))
        mgr.register(Tool(name="load_skill", description="Load Skill", handler=h, schema={}))

        # review Agent: 可调用 doc_search + doc_proofread，不能调用 doc_summarize
        review_defs = mgr.get_function_definitions_for_agent("review")
        review_names = {d["function"]["name"] for d in review_defs}
        assert "doc_search" in review_names
        assert "doc_proofread" in review_names
        assert "load_skill" in review_names
        assert "doc_summarize" not in review_names

        # technical Agent: 可调用 doc_search + doc_summarize，不能调用 doc_proofread
        tech_defs = mgr.get_function_definitions_for_agent("technical")
        tech_names = {d["function"]["name"] for d in tech_defs}
        assert "doc_search" in tech_names
        assert "doc_summarize" in tech_names
        assert "load_skill" in tech_names
        assert "doc_proofread" not in tech_names

        # escalation Agent: 无工具
        esc_defs = mgr.get_function_definitions_for_agent("escalation")
        assert len(esc_defs) == 0

    def test_unknown_agent_type_returns_empty(self):
        """未知 Agent 类型返回空列表。"""
        mgr = MCPToolManager(api_key="test_key", base_url="http://localhost")
        defs = mgr.get_function_definitions_for_agent("nonexistent")
        assert defs == []


# ── LLMResponse.from_raw() ────────────────────────────────────────────────────

class TestLLMResponseFromRaw:
    """测试 LLMResponse.from_raw() 解析能力。"""

    def test_parse_plain_text_response(self):
        """解析纯文本响应（向后兼容）。"""
        raw = {
            "choices": [{
                "message": {"role": "assistant", "content": "Hello, world!"}
            }],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.content[0].text == "Hello, world!"
        assert resp.content[0].tool_calls is None
        assert resp.usage["input_tokens"] == 10
        assert resp.usage["output_tokens"] == 5

    def test_parse_tool_calls_response(self):
        """解析包含 tool_calls 的响应。"""
        raw = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Let me search for that.",
                    "tool_calls": [{
                        "id": "call_123",
                        "type": "function",
                        "function": {
                            "name": "doc_search",
                            "arguments": '{"query": "test query", "top_k": 5}',
                        },
                    }],
                }
            }],
            "usage": {"input_tokens": 20, "output_tokens": 30},
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.content[0].text == "Let me search for that."
        assert resp.content[0].tool_calls is not None
        assert len(resp.content[0].tool_calls) == 1
        tc = resp.content[0].tool_calls[0]
        assert tc["id"] == "call_123"
        assert tc["name"] == "doc_search"
        assert tc["arguments"] == {"query": "test query", "top_k": 5}

    def test_parse_multiple_tool_calls(self):
        """解析多个并行 tool_calls。"""
        raw = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "doc_search", "arguments": '{"query": "a"}'},
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {"name": "knowledge_search", "arguments": '{"query": "b"}'},
                        },
                    ],
                }
            }],
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.content[0].text is None
        assert len(resp.content[0].tool_calls) == 2
        assert resp.content[0].tool_calls[0]["name"] == "doc_search"
        assert resp.content[0].tool_calls[1]["name"] == "knowledge_search"

    def test_parse_empty_response(self):
        """解析空 choices 响应。"""
        raw = {"choices": []}
        resp = LLMResponse.from_raw(raw)
        assert resp.content == []
        assert resp.usage is None

    def test_parse_deepseek_usage_format(self):
        """解析 DeepSeek 格式的 usage（input_tokens/output_tokens）。"""
        raw = {
            "choices": [{"message": {"content": "test"}}],
            "usage": {"input_tokens": 15, "output_tokens": 7},
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.usage["input_tokens"] == 15
        assert resp.usage["output_tokens"] == 7

    def test_parse_openai_usage_format(self):
        """解析 OpenAI 格式的 usage（prompt_tokens/completion_tokens）。"""
        raw = {
            "choices": [{"message": {"content": "test"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.usage["input_tokens"] == 20
        assert resp.usage["output_tokens"] == 10

    def test_parse_json_arguments(self):
        """tool_calls 中 arguments 已预解析为 dict。"""
        raw = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_json",
                        "type": "function",
                        "function": {
                            "name": "test",
                            "arguments": {"key": "value"},  # 已是 dict
                        },
                    }],
                }
            }],
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.content[0].tool_calls[0]["arguments"] == {"key": "value"}

    def test_parse_invalid_json_arguments(self):
        """tool_calls arguments 是非法 JSON 时返回空 dict。"""
        raw = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_bad",
                        "type": "function",
                        "function": {
                            "name": "test",
                            "arguments": "not valid json {{{",
                        },
                    }],
                }
            }],
        }
        resp = LLMResponse.from_raw(raw)
        assert resp.content[0].tool_calls[0]["arguments"] == {}


# ── ToolCall 数据类 ───────────────────────────────────────────────────────────

class TestToolCallDataclass:
    """测试 ToolCall 轻量数据类。"""

    def test_create_tool_call(self):
        tc = ToolCall(id="call_1", name="doc_search", arguments={"query": "test"})
        assert tc.id == "call_1"
        assert tc.name == "doc_search"
        assert tc.arguments == {"query": "test"}

    def test_default_arguments(self):
        tc = ToolCall(id="call_2", name="test")
        assert tc.arguments == {}


# ── ToolTrace thought 字段 ────────────────────────────────────────────────────

class TestToolTraceThought:
    """测试 ToolTrace 新增的 thought 字段。"""

    def test_tool_trace_with_thought(self):
        from agents.react_executor import ToolTrace

        trace = ToolTrace(
            id="trace_1",
            request_id="req_1",
            user_id="user_1",
            conv_id="conv_1",
            step_index=1,
            tool_name="doc_search",
            decision_reason="function_calling",
            params={"query": "test"},
            success=True,
            observation="Found 3 results",
            thought="I need to search for documents about testing.",
        )
        assert trace.thought == "I need to search for documents about testing."

    def test_tool_trace_default_thought(self):
        from agents.react_executor import ToolTrace

        trace = ToolTrace(
            id="trace_2",
            request_id="req_2",
            user_id="user_2",
            conv_id="conv_2",
            step_index=1,
            tool_name="",
            decision_reason="final_answer",
            params={},
            success=True,
            observation="",
        )
        assert trace.thought == ""  # 默认空字符串
