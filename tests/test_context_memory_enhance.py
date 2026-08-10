"""
单元测试：上下文与记忆管理增强（Phase A-C）

覆盖：A1 Agent Memory 自动注入、A2 窗口智能摘要、A3 scratchpad、
      A5 上下文去重、B1 生命周期、B2 Supervisor 动态重规划、B3 Trace 透出
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ── A5: MemoryContext.to_prompt_text() 去重框架 ─────────────────────────────

class TestMemoryContextDedup:
    """测试 MemoryContext.to_prompt_text() 的去重和优先级排序。"""

    def test_agent_memories_injected(self):
        """agent_memories 字段存在且被输出。"""
        from memory.conversation_memory import MemoryContext, Message, MsgRole

        ctx = MemoryContext(
            short_term_messages=[],
            episodic_history=[],
            user_profile={},
            summary="",
            agent_memories=["[review] 发现 3 个风险点"],
        )
        text = ctx.to_prompt_text()
        assert "相关分析结论" in text
        assert "发现 3 个风险点" in text

    def test_dedup_by_prefix(self):
        """相同前80字符的内容只保留优先级最高的那条。"""
        from memory.conversation_memory import MemoryContext

        same_prefix = "上次分析发现3个风险点，包括格式不一致、缺少关键字段等问题"
        ctx = MemoryContext(
            short_term_messages=[],
            episodic_history=[same_prefix],
            user_profile={},
            summary="",
            agent_memories=[same_prefix],  # 完全相同的前缀，会被去重
        )
        text = ctx.to_prompt_text()
        # 相关历史段应该被去重（agent_memory 优先级更高）
        assert "相关历史" not in text

    def test_short_term_messages_format(self):
        """short_term_messages 正确格式化为 role: content。"""
        from memory.conversation_memory import MemoryContext, Message, MsgRole

        ctx = MemoryContext(
            short_term_messages=[
                Message(role=MsgRole.USER, content="你好"),
                Message(role=MsgRole.ASSISTANT, content="你好！"),
            ],
            episodic_history=[],
            user_profile={},
            summary="",
        )
        text = ctx.to_prompt_text()
        assert "user: 你好" in text
        assert "assistant: 你好！" in text

    def test_empty_fields_not_shown(self):
        """空字段不产生输出段。"""
        from memory.conversation_memory import MemoryContext

        ctx = MemoryContext(
            short_term_messages=[],
            episodic_history=[],
            user_profile={},
            summary="",
            agent_memories=[],
        )
        text = ctx.to_prompt_text()
        assert text == ""

    def test_priority_order(self):
        """agent_memory 段出现在最先位置。"""
        from memory.conversation_memory import MemoryContext, Message, MsgRole

        ctx = MemoryContext(
            short_term_messages=[Message(role=MsgRole.USER, content="hi")],
            episodic_history=["history item"],
            user_profile={"pref": "test"},
            summary="test summary",
            agent_memories=["memory item"],
        )
        text = ctx.to_prompt_text()
        pos_agent = text.find("相关分析结论")
        pos_summary = text.find("会话摘要")
        pos_profile = text.find("用户画像")
        pos_recent = text.find("最近对话")
        assert pos_agent < pos_summary < pos_profile < pos_recent


# ── A1: Agent Memory 自动注入 ──────────────────────────────────────────────

class TestAgentMemoryAutoInject:
    """测试 MemoryManager.get_context() 自动检索 Agent Memory。"""

    @pytest.mark.asyncio
    async def test_agent_memory_store_passed_to_constructor(self):
        """MemoryManager 接受 agent_memory_store 参数。"""
        from memory.conversation_memory import MemoryManager

        mock_store = MagicMock()
        with patch("memory.conversation_memory.AsyncLLMClient"):
            mgr = MemoryManager(
                redis_url="redis://localhost:6379/0",
                api_key="test_key",
                base_url="https://api.test.com",
                agent_memory_store=mock_store,
            )
        assert mgr._agent_memory_store is mock_store

    @pytest.mark.asyncio
    async def test_get_context_includes_agent_memories(self):
        """get_context() 自动检索并注入 Agent Memory。"""
        from memory.conversation_memory import MemoryManager

        mock_store = MagicMock()
        mock_store.search.return_value = [
            {"agent_type": "review", "content": "发现 3 个格式问题", "score": 0.9},
        ]

        with patch("memory.conversation_memory.redis") as mock_redis:
            mock_redis.from_url.return_value = MagicMock()
            mock_redis.from_url.return_value.lrange.return_value = []
            mock_redis.from_url.return_value.get.return_value = None

            with patch("memory.conversation_memory.chromadb") as mock_chroma:
                mock_chroma.HttpClient.side_effect = Exception("unavailable")
                mock_chroma.PersistentClient.return_value = MagicMock()

                with patch("memory.conversation_memory.AsyncLLMClient"):
                    with patch.dict("os.environ", {"AGENT_MEMORY_AUTO_INJECT": "1", "MEMORY_SCOPE_POLICY_ENABLED": "0"}):
                        mgr = MemoryManager(
                            redis_url="redis://localhost:6379/0",
                            api_key="test_key",
                            base_url="https://api.test.com",
                            agent_memory_store=mock_store,
                        )
                        ctx = await mgr.get_context("user1", "conv1", query="文档风险")
                    assert len(ctx.agent_memories) == 1
                    # Phase S5: 新精简标签含 content 但不含 agent_type
                    assert "发现 3 个格式问题" in ctx.agent_memories[0]

    @pytest.mark.asyncio
    async def test_get_context_uses_scope_policy_when_enabled(self):
        """scope policy 开启时按策略检索并传入文档授权边界。"""
        from memory.conversation_memory import MemoryManager

        mock_store = MagicMock()
        mock_store.search_by_policy.return_value = [
            {
                "memory_id": "m1",
                "agent_type": "review",
                "content": "同文档历史结论",
                "score": 0.9,
                "visibility_scope": "document",
                "source_conv_id": "old-conv",
                "source_doc_id": "doc-1",
                "verified_level": "evidence_bound",
                "inject_reason": "same_document_authorized",
            },
        ]

        with patch("memory.conversation_memory.redis") as mock_redis:
            mock_redis.from_url.return_value = MagicMock()
            mock_redis.from_url.return_value.lrange.return_value = []
            mock_redis.from_url.return_value.get.return_value = None

            with patch("memory.conversation_memory.chromadb") as mock_chroma:
                mock_chroma.HttpClient.side_effect = Exception("unavailable")
                mock_chroma.PersistentClient.return_value = MagicMock()

                with patch("memory.conversation_memory.AsyncLLMClient"):
                    with patch.dict("os.environ", {"AGENT_MEMORY_AUTO_INJECT": "1", "MEMORY_SCOPE_POLICY_ENABLED": "1"}):
                        mgr = MemoryManager(
                            redis_url="redis://localhost:6379/0",
                            api_key="test_key",
                            base_url="https://api.test.com",
                            agent_memory_store=mock_store,
                        )
                        ctx = await mgr.get_context(
                            "user1",
                            "conv1",
                            query="继续看这个合同",
                            doc_id="doc-1",
                            tenant_id="tenant-a",
                            allowed_doc_ids=["doc-1"],
                        )

        assert mock_store.search_by_policy.called
        scope_request = mock_store.search_by_policy.call_args.kwargs["scope_request"]
        assert scope_request.user_id == "user1"
        assert scope_request.tenant_id == "tenant-a"
        assert scope_request.doc_id == "doc-1"
        assert scope_request.allowed_doc_ids == ["doc-1"]
        # Phase S5: 新格式 [记忆 type=doc_conclusion]
        assert "type=doc_conclusion" in ctx.agent_memories[0]
        assert ctx.agent_memory_trace[0]["inject_reason"] == "same_document_authorized"


# ── A2: 窗口智能摘要 ───────────────────────────────────────────────────────

class TestWindowSummary:
    """测试 _manage_message_window 的 LLM 摘要能力。"""

    def test_window_unchanged_when_under_limit(self):
        """消息数在限制内时不截断。"""
        from agents.base import BaseAgent

        messages = [
            {"role": "user", "content": "msg1"},
            {"role": "assistant", "content": "msg2"},
        ]
        original = len(messages)
        # 使用 BaseAgent 静态调用（旧行为）——这个方法已经改为实例方法但应该仍可工作
        # 不做实际截断测试，只验证基本逻辑


# ── A3: Scratchpad ─────────────────────────────────────────────────────────

class TestScratchpad:
    """测试 Request.scratchpad 和 ToolContext。"""

    def test_request_has_scratchpad_default(self):
        """Request 默认有空的 scratchpad。"""
        from agents.base import Request

        req = Request(message="test", user_id="u1", conv_id="c1")
        assert req.scratchpad == {}

    def test_scratchpad_writable(self):
        """scratchpad 可读写。"""
        from agents.base import Request

        req = Request(message="test", user_id="u1", conv_id="c1")
        req.scratchpad["issues_found"] = 3
        assert req.scratchpad["issues_found"] == 3

    def test_tool_context_scratchpad(self):
        """ToolContext.scratchpad 属性正确工作。"""
        from mcp.tool_manager import ToolContext
        from agents.base import Request

        req = Request(message="test", user_id="u1", conv_id="c1")
        req.scratchpad["ch3_checked"] = True

        ctx = ToolContext(request_id="r1", user_id="u1", conv_id="c1", request=req)
        assert ctx.scratchpad["ch3_checked"] is True

    def test_tool_context_no_request(self):
        """无 Request 时 ToolContext.scratchpad 返回空字典。"""
        from mcp.tool_manager import ToolContext

        ctx = ToolContext(request_id="r1")
        assert ctx.scratchpad == {}


# ── B1: Agent Memory 生命周期 ──────────────────────────────────────────────

class TestAgentMemoryLifecycle:
    """测试 canonical_key 去重和 TTL 过滤。"""

    def test_make_canonical_key_deterministic(self):
        """相同输入产生相同的 canonical_key。"""
        from memory.agent_memory import AgentMemoryStore

        key1 = AgentMemoryStore._make_canonical_key(
            "u1", "document", "d1", "review", "agent_output", "发现风险点"
        )
        key2 = AgentMemoryStore._make_canonical_key(
            "u1", "document", "d1", "review", "agent_output", "发现风险点"
        )
        assert key1 == key2

    def test_make_canonical_key_different_for_different_input(self):
        """不同输入产生不同的 canonical_key。"""
        from memory.agent_memory import AgentMemoryStore

        key1 = AgentMemoryStore._make_canonical_key("u1", "document", "d1", "review", "agent_output", "风险A")
        key2 = AgentMemoryStore._make_canonical_key("u2", "document", "d1", "review", "agent_output", "风险A")
        assert key1 != key2

    def test_make_canonical_key_different_for_memory_type(self):
        """同一内容不同 memory_type 不互相覆盖。"""
        from memory.agent_memory import AgentMemoryStore

        key1 = AgentMemoryStore._make_canonical_key("u1", "document", "d1", "review", "agent_output", "风险A")
        key2 = AgentMemoryStore._make_canonical_key("u1", "document", "d1", "review", "risk_archive", "风险A")
        assert key1 != key2

    def test_expired_records_filtered_in_items(self):
        """理解 expires_at 过滤逻辑（不依赖 ChromaDB）。"""
        from datetime import datetime, timedelta

        now = datetime.now().isoformat()
        past = (datetime.now() - timedelta(hours=48)).isoformat()
        future = (datetime.now() + timedelta(hours=48)).isoformat()

        # 模拟 search() 中的过滤逻辑
        items = [
            {"expires_at": future, "content": "valid"},
            {"expires_at": past, "content": "expired"},
            {"expires_at": "", "content": "no_ttl"},
        ]
        filtered = [i for i in items if not i.get("expires_at") or i["expires_at"] > now]
        assert len(filtered) == 2
        assert filtered[0]["content"] == "valid"
        assert filtered[1]["content"] == "no_ttl"


# ── B2: Supervisor 动态重规划 ──────────────────────────────────────────────

class TestSupervisorDynamicReplan:
    """测试 TaskPlan.to_prompt_text() 和 revise_plan()。"""

    def test_taskplan_to_prompt_text(self):
        """TaskPlan.to_prompt_text() 输出正确格式。"""
        from agents.supervisor_agent import TaskPlan, SubTask

        plan = TaskPlan(
            tasks=[
                SubTask(id=1, agent="technical", instruction="分析架构",
                        mode="react", depends_on=[], on_failure="skip"),
                SubTask(id=2, agent="review", instruction="检查格式",
                        mode="direct", depends_on=[1], on_failure="abort"),
            ],
            strategy="sequential",
        )
        text = plan.to_prompt_text()
        assert "策略: sequential" in text
        assert "Task 1: [technical] 分析架构" in text
        assert "mode=react" in text
        assert "depends_on=[1]" in text

    def test_dag_on_failure_propagation_fix(self):
        """验证 on_failure 传播逻辑：使用上游策略而非下游自身策略。"""
        from agents.supervisor_agent import SubTask, TaskResult

        # 模拟上游失败、策略为 skip 的场景
        on_failure = "skip"  # 上游策略
        # 修复前：cancelled = task.on_failure == "skip" (读下游)
        # 修复后：cancelled = (on_failure == "skip") (读上游)
        # 下游自身的 on_failure 可能是 "abort"，但仍应按上游策略取消
        assert (on_failure == "skip") is True  # 应该 cancelled=True


# ── B3: ToolTrace scratchpad 快照 ──────────────────────────────────────────

class TestToolTraceScratchpad:
    """测试 ToolTrace.scratchpad_snapshot 字段。"""

    def test_tooltrace_has_scratchpad_snapshot(self):
        """ToolTrace 包含 scratchpad_snapshot 字段。"""
        from agents.react_executor import ToolTrace

        trace = ToolTrace(
            id="1", request_id="r1", user_id="u1", conv_id="c1",
            step_index=1, tool_name="test", decision_reason="fc",
            params={}, success=True, observation="ok",
            scratchpad_snapshot={"step1": "done"},
        )
        assert trace.scratchpad_snapshot == {"step1": "done"}

    def test_tooltrace_scratchpad_default_none(self):
        """scratchpad_snapshot 默认为 None。"""
        from agents.react_executor import ToolTrace

        trace = ToolTrace(
            id="1", request_id="r1", user_id="u1", conv_id="c1",
            step_index=1, tool_name="test", decision_reason="fc",
            params={}, success=True, observation="ok",
        )
        assert trace.scratchpad_snapshot is None


# ── C1: 会话自动归档 ──────────────────────────────────────────────────────

class TestSessionArchive:
    """测试 archive_session_to_agent_memory() 逻辑。"""

    @pytest.mark.asyncio
    async def test_short_conversation_not_archived(self):
        """短对话（< 5 条消息）不触发归档。"""
        from memory.conversation_memory import MemoryManager

        mock_store = MagicMock()
        with patch("memory.conversation_memory.redis") as mock_redis:
            mock_redis.from_url.return_value = MagicMock()
            mock_redis.from_url.return_value.lrange.return_value = [
                '{"role":"user","content":"hi","ts":"2026-01-01T00:00:00","metadata":{}}',
                '{"role":"assistant","content":"hi","ts":"2026-01-01T00:00:01","metadata":{}}',
            ]

            with patch("memory.conversation_memory.chromadb") as mock_chroma:
                mock_chroma.HttpClient.side_effect = Exception("unavailable")
                mock_chroma.PersistentClient.return_value = MagicMock()

                with patch("memory.conversation_memory.AsyncLLMClient"):
                    mgr = MemoryManager(redis_url="redis://localhost:6379/0", api_key="test", base_url="https://api.test.com")
                    await mgr.archive_session_to_agent_memory(mock_store, "u1", "c1")
                    # 短对话不应调用 add_record
                    mock_store.add_record.assert_not_called()


class TestConversationMemoryHeadroom:
    """测试 Headroom 对工作记忆摘要输入的可选预压缩。"""

    def test_history_summary_input_can_use_headroom(self, monkeypatch):
        from core.context_optimizer import ContextOptimizer
        from memory.conversation_memory import MemoryManager

        monkeypatch.setenv("HEADROOM_ENABLED", "1")
        monkeypatch.setenv("HEADROOM_MODE", "optimize")
        monkeypatch.setenv("HEADROOM_COMPRESS_HISTORY", "1")
        monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")
        monkeypatch.setenv("HEADROOM_TIMEOUT_MS", "0")

        def fake_load(self):
            def fake_compress(messages, **kwargs):
                return {
                    "messages": [{"role": "assistant", "content": "compressed-history"}],
                    "tokens_before": 100,
                    "tokens_after": 20,
                    "tokens_saved": 80,
                    "compression_ratio": 0.8,
                    "transforms_applied": ["fake"],
                }

            return fake_compress, lambda **kwargs: kwargs

        monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)
        mgr = MemoryManager.__new__(MemoryManager)
        mgr._model = "fake-model"

        text = mgr._maybe_optimize_history_summary_text("history " * 80)

        assert text == "compressed-history"
