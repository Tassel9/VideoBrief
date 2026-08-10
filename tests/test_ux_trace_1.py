# tests/test_ux_trace_1.py — UX-TRACE-1 单元测试
"""
覆盖 Phase 1–5 后端变更：
- DocumentChatRequest answer_mode 校验
- _truncate / _count_result_items / _build_trace_summary 辅助函数
- BaseAgent._MODE_MAX_TOKENS 和 _build_system_prompt
- /documents/chat 传递 answer_mode 和返回 trace_summary
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import api.main as main
from fastapi import HTTPException
from agents.react_executor import ReActExecutionResult, ToolTrace
from agents.base import BaseAgent as CoreBaseAgent
from agents.output_budget import ANSWER_MODE_OUTPUT_TOKENS
from core.llm_client import AsyncLLMClient


# ── Test Fixtures ────────────────────────────────────────────────────────────

def _make_tool_trace(**overrides) -> ToolTrace:
    """构建一个典型的 ToolTrace 用于测试。"""
    defaults = dict(
        id="trace-1",
        request_id="req-1",
        user_id="user-1",
        conv_id="conv-1",
        step_index=0,
        tool_name="doc_search",
        decision_reason="用户请求检索文档",
        params={"query": "测试查询", "top_k": 4, "doc_id": "doc-1"},
        success=True,
        observation="找到 2 条结果",
        result_data=[{"chunk": 0, "content": "片段0"}, {"chunk": 1, "content": "片段1"}],
        doc_id="doc-1",
        error=None,
        latency_ms=120.5,
        cached=False,
        reranked=False,
    )
    defaults.update(overrides)
    return ToolTrace(**defaults)


class FakeMemoryContext:
    short_term_messages = []

    def to_prompt_text(self):
        return ""


class FakeMemory:
    async def get_context(self, user_id, conv_id, query=""):
        return FakeMemoryContext()

    async def add_message(self, *args, **kwargs):
        return None


class FakeOrchestrator:
    async def run(self, req):
        return SimpleNamespace(
            response="测试回答",
            agent_type=SimpleNamespace(value="general"),
            latency_ms=500.0,
            agent_outputs=[],
            react_traces=[_make_tool_trace(request_id=req.request_id)],
            request_id=req.request_id,
        )


class FakeRequest:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


# ── 1. DocumentChatRequest answer_mode 校验 ─────────────────────────────────

class DocumentChatRequestValidationTests(unittest.TestCase):
    """测试 DocumentChatRequest 的 answer_mode 字段校验。"""

    def test_default_answer_mode_is_standard(self):
        req = main.DocumentChatRequest(message="你好")
        self.assertEqual(req.answer_mode, "standard")

    def test_valid_modes_accepted(self):
        for mode in ("brief", "standard", "detailed"):
            req = main.DocumentChatRequest(message="测试", answer_mode=mode)
            self.assertEqual(req.answer_mode, mode)

    def test_invalid_mode_raises_validation_error(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            main.DocumentChatRequest(message="测试", answer_mode="invalid")

    def test_empty_mode_raises_validation_error(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            main.DocumentChatRequest(message="测试", answer_mode="")

    def test_show_trace_defaults_to_true(self):
        req = main.DocumentChatRequest(message="你好")
        self.assertTrue(req.show_trace)

    def test_show_trace_can_be_false(self):
        req = main.DocumentChatRequest(message="你好", show_trace=False)
        self.assertFalse(req.show_trace)


# ── 2. _truncate 辅助函数 ────────────────────────────────────────────────────

class TruncateTests(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(main._truncate("hello", 10), "hello")

    def test_exact_length_unchanged(self):
        self.assertEqual(main._truncate("1234567890", 10), "1234567890")

    def test_long_text_truncated(self):
        result = main._truncate("123456789012345", 10)
        self.assertEqual(result, "1234567890…")
        self.assertEqual(len(result), 11)  # 10 chars + …

    def test_empty_string(self):
        self.assertEqual(main._truncate("", 5), "")


# ── 3. _count_result_items 辅助函数 ──────────────────────────────────────────

class CountResultItemsTests(unittest.TestCase):
    def test_list_returns_length(self):
        self.assertEqual(main._count_result_items([1, 2, 3]), 3)

    def test_empty_list_returns_zero(self):
        self.assertEqual(main._count_result_items([]), 0)

    def test_dict_with_results_list(self):
        self.assertEqual(main._count_result_items({"results": [1, 2]}), 2)

    def test_dict_without_results_returns_zero(self):
        self.assertEqual(main._count_result_items({"foo": "bar"}), 0)

    def test_none_returns_zero(self):
        self.assertEqual(main._count_result_items(None), 0)

    def test_string_returns_zero(self):
        self.assertEqual(main._count_result_items("not a list"), 0)


# ── 4. _build_trace_summary 辅助函数 ─────────────────────────────────────────

class BuildTraceSummaryTests(unittest.TestCase):
    def test_builds_summary_from_traces_and_evidence(self):
        trace = _make_tool_trace()
        evidence = [{"source_type": "document_chunk", "content_preview": "测试"}]

        summary = main._build_trace_summary(
            traces=[trace],
            evidence_items=evidence,
            latency_ms=3200.5,
        )

        self.assertEqual(summary["tool_count"], 1)
        self.assertEqual(summary["source_count"], 1)
        self.assertEqual(summary["latency_ms"], 3200.5)
        self.assertEqual(len(summary["steps"]), 1)

        step = summary["steps"][0]
        self.assertEqual(step["tool_name"], "doc_search")
        self.assertEqual(step["status"], "success")
        self.assertIn("query=", step["params_summary"])
        self.assertEqual(step["result_summary"], "命中 2 条结果")
        self.assertFalse(step["cached"])

    def test_cached_flag_reflected(self):
        trace = _make_tool_trace(cached=True)
        summary = main._build_trace_summary(traces=[trace], evidence_items=[], latency_ms=100)
        self.assertTrue(summary["steps"][0]["cached"])

    def test_failed_tool_shows_failed_status(self):
        trace = _make_tool_trace(success=False, result_data=None)
        summary = main._build_trace_summary(traces=[trace], evidence_items=[], latency_ms=100)
        self.assertEqual(summary["steps"][0]["status"], "failed")
        self.assertEqual(summary["steps"][0]["result_summary"], "无结果")

    def test_empty_traces(self):
        summary = main._build_trace_summary(traces=[], evidence_items=[], latency_ms=50)
        self.assertEqual(summary["tool_count"], 0)
        self.assertEqual(summary["source_count"], 0)
        self.assertEqual(summary["steps"], [])

    def test_retrieval_summary_separates_candidate_and_final_k(self):
        summary = main._build_trace_summary(
            traces=[],
            evidence_items=[{"content": "evidence"}],
            latency_ms=50,
            retrieval_trace={
                "candidate_k": 20,
                "requested_top_k": 5,
                "effective_max_per_document": 5,
                "final": [{"chunk_id": "doc:1"}, {"chunk_id": "doc:2"}],
                "excluded": [{"chunk_id": "doc:3"}],
            },
        )

        self.assertEqual(summary["retrieval"]["candidate_k"], 20)
        self.assertEqual(summary["retrieval"]["requested_top_k"], 5)
        self.assertEqual(summary["retrieval"]["returned_count"], 2)
        self.assertEqual(summary["retrieval"]["final_chunk_ids"], ["doc:1", "doc:2"])

    def test_filters_sensitive_params(self):
        trace = _make_tool_trace(params={
            "query": "测试",
            "api_key": "secret-123",
            "token": "bearer-token",
            "password": "p@ss",
            "top_k": 4,
        })
        summary = main._build_trace_summary(traces=[trace], evidence_items=[], latency_ms=100)
        params_text = summary["steps"][0]["params_summary"]
        self.assertNotIn("api_key", params_text)
        self.assertNotIn("token", params_text)
        self.assertNotIn("password", params_text)
        self.assertIn("query=", params_text)
        self.assertIn("top_k=", params_text)

    def test_truncates_long_params(self):
        trace = _make_tool_trace(params={"query": "a" * 100})
        summary = main._build_trace_summary(traces=[trace], evidence_items=[], latency_ms=100)
        params_text = summary["steps"][0]["params_summary"]
        # query= + 40 chars max + …
        self.assertLessEqual(len(params_text), len("query=") + 41)

    def test_limits_params_to_three(self):
        trace = _make_tool_trace(params={"a": "1", "b": "2", "c": "3", "d": "4", "e": "5"})
        summary = main._build_trace_summary(traces=[trace], evidence_items=[], latency_ms=100)
        params_text = summary["steps"][0]["params_summary"]
        # 只应包含前3个参数
        parts = params_text.split(", ")
        self.assertLessEqual(len(parts), 3)


# ── 5. BaseAgent._MODE_MAX_TOKENS 和 _build_system_prompt ────────────────────

class FakeLLMClient:
    """一个足够假的 LLM 客户端，用于初始化 BaseAgent。"""
    class messages:
        @staticmethod
        async def create(**kwargs):
            return SimpleNamespace(content=[SimpleNamespace(text="fake response")])


class BaseAgentSystemPromptTests(unittest.TestCase):
    """测试唯一 BaseAgent 的回答模式约束。"""

    @classmethod
    def setUpClass(cls):
        cls.fake_client = FakeLLMClient()

    def _make_agent(self, agent_cls, system_prompt="默认提示词"):
        """创建一个最小化的 Agent 实例用于测试 prompt 构建。"""
        agent = agent_cls(client=self.fake_client, model="test-model")
        agent.system_prompt = system_prompt
        return agent

    def test_core_mode_max_tokens_config(self):
        self.assertEqual(CoreBaseAgent._MODE_MAX_TOKENS, ANSWER_MODE_OUTPUT_TOKENS)

    def test_core_build_system_prompt_brief(self):
        agent = self._make_agent(CoreBaseAgent, "基础提示词")
        result = agent._build_system_prompt("brief")
        self.assertIn("基础提示词", result)
        self.assertIn("简短模式", result)

    def test_core_build_system_prompt_detailed(self):
        agent = self._make_agent(CoreBaseAgent, "基础提示词")
        result = agent._build_system_prompt("detailed")
        self.assertIn("基础提示词", result)
        self.assertIn("详细模式", result)

    def test_core_build_system_prompt_standard(self):
        agent = self._make_agent(CoreBaseAgent, "基础提示词")
        result = agent._build_system_prompt("standard")
        self.assertIn("基础提示词", result)
        self.assertIn("当前日期", result)


# ── 6. /documents/chat 端到端行为 ────────────────────────────────────────────

class CustomModelValidationTests(unittest.TestCase):
    def _model(self, **overrides):
        data = {
            "name": "custom",
            "provider": "openai-compatible",
            "api_key": "sk-test",
            "base_url": "https://api.example.com/v1",
            "model_id": "custom-model",
        }
        data.update(overrides)
        return main.CustomModelInput(**data)

    def test_valid_https_public_url_passes(self):
        main._validate_custom_model(self._model())

    def test_http_url_is_rejected(self):
        with self.assertRaises(HTTPException):
            main._validate_custom_model(self._model(base_url="http://api.example.com/v1"))

    def test_private_ip_url_is_rejected(self):
        with self.assertRaises(HTTPException):
            main._validate_custom_model(self._model(base_url="https://192.168.1.10/v1"))


class DocumentChatAnswerModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # 在 memory.conversation_memory 被导入前，先注入假的 chromadb 到 sys.modules
        import sys
        self._chromadb_patched = "chromadb" not in sys.modules
        if self._chromadb_patched:
            sys.modules["chromadb"] = MagicMock()

        self.old_orchestrator = main._orchestrator
        self.old_memory = main._memory
        self.old_tool_manager = main._tool_manager
        self.old_agent_memory = main._agent_memory

        main._orchestrator = FakeOrchestrator()
        main._memory = FakeMemory()
        main._tool_manager = object()
        main._agent_memory = None

    async def asyncTearDown(self):
        import sys
        if self._chromadb_patched:
            sys.modules.pop("chromadb", None)

        main._orchestrator = self.old_orchestrator
        main._memory = self.old_memory
        main._tool_manager = self.old_tool_manager
        main._agent_memory = self.old_agent_memory

    async def test_answer_mode_passed_to_orchestrator(self):
        """验证 answer_mode 传递到 Orchestrator Request 中。"""
        captured_req = None
        original_run = main._orchestrator.run

        async def capture_run(req):
            nonlocal captured_req
            captured_req = req
            return await original_run(req)

        main._orchestrator.run = capture_run

        try:
            req = FakeRequest(
                message="测试消息",
                user_id="user-1",
                conv_id=None,
                doc_id=None,
                top_k=4,
                answer_mode="detailed",
                show_trace=True,
            )
            await main.document_chat(req)
            self.assertIsNotNone(captured_req)
            self.assertEqual(captured_req.answer_mode, "detailed")
        finally:
            main._orchestrator.run = original_run

    async def test_response_includes_trace_summary_when_show_trace_true(self):
        """show_trace=True 时，响应包含 trace_summary。"""
        req = FakeRequest(
            message="测试",
            user_id="user-1",
            conv_id=None,
            doc_id=None,
            top_k=4,
            answer_mode="standard",
            show_trace=True,
        )
        response = await main.document_chat(req)
        self.assertIn("trace_summary", response)
        self.assertEqual(response["trace_summary"]["tool_count"], 1)

    async def test_response_excludes_trace_summary_when_show_trace_false(self):
        """show_trace=False 时，响应不含 trace_summary。"""
        req = FakeRequest(
            message="测试",
            user_id="user-1",
            conv_id=None,
            doc_id=None,
            top_k=4,
            answer_mode="standard",
            show_trace=False,
        )
        response = await main.document_chat(req)
        self.assertNotIn("trace_summary", response)

    async def test_response_always_includes_sources_and_tool_traces(self):
        """无论 show_trace 如何，sources 和 tool_traces 始终返回。"""
        req = FakeRequest(
            message="测试",
            user_id="user-1",
            conv_id=None,
            doc_id=None,
            top_k=4,
            answer_mode="standard",
            show_trace=False,
        )
        response = await main.document_chat(req)
        self.assertIn("sources", response)
        self.assertIn("tool_traces", response)
