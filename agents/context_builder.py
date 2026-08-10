"""
ContextBuilder — 短期记忆窗口压缩器

负责当前 session 消息历史的滑动窗口裁剪和 LLM 摘要压缩。
不涉及长期记忆检索（由 MemoryManager 负责）和工作记忆组装（由调用方负责）。

注：DocFlow 的四层记忆架构定义见 memory/conversation_memory.py 和
doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md。

设计原则
--------
1. **两种压缩策略**：
   - 滑动窗口：保留最近 N 轮原文，保证即时语境流畅
   - LLM 摘要：Token 超阈值时压缩远期消息为结构化摘要

2. **简化原则**：
   - 固定阈值，不需要 CompactionLearner 自适应学习
   - 不需要 Headroom 外部服务
   - 不需要轻量文本压缩备用方案
   - 不需要原文备份存储
   - 工具结果引用化而非持久化预算管理

使用方式
--------
.. code-block:: python

    from agents.context_builder import ContextBuilder, CompactEvent, ContextLengthExceededError

    builder = ContextBuilder(client=llm_client, model="gpt-4")
    events = await builder.compact_message_window(
        messages,
        request_context={"user_id": "u1", "conv_id": "c1"},
        max_messages=6,
        summary_target_messages=12,
    )
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ── 异常 ──────────────────────────────────────────────────────────────────────

class ContextLengthExceededError(Exception):
    """上下文长度超过模型限制，且恢复预算已耗尽。"""
    pass


# ── 事件 ──────────────────────────────────────────────────────────────────────

@dataclass
class CompactEvent:
    """压缩事件，记录每次压缩操作的统计信息。"""
    stage: str
    before_messages: int
    after_messages: int
    before_chars: int = 0
    after_chars: int = 0
    omitted_count: int = 0
    detail: str = ""

    @property
    def level(self) -> str:
        return self.stage

    @property
    def before_count(self) -> int:
        return self.before_messages

    @property
    def after_count(self) -> int:
        return self.after_messages


# ── 工具函数 ──────────────────────────────────────────────────────────────────

def _message_chars(messages: List[Dict[str, Any]]) -> int:
    return sum(len(str(msg.get("content") or "")) for msg in messages)


def _estimate_tokens(text: str) -> int:
    """粗略估算 token 数（~4 chars/token）。"""
    return max(1, len(text) // 4)


def _estimate_messages_tokens(messages: List[Dict[str, Any]]) -> int:
    return _estimate_tokens(
        "".join(str(m.get("content") or "") for m in messages)
    )


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# ── ContextBuilder ────────────────────────────────────────────────────────────

class ContextBuilder:
    """简化的上下文组装器。

    核心策略（按优先级）：
    1. 滑动窗口：消息数超过 snip_max 时，保留头部 + 尾部，中间替换为占位符
    2. Token 阈值：估算 token 超阈值时，对远期消息做 LLM 摘要
    3. 工具结果引用化：长工具输出截断为引用标识
    4. 主动压缩：LLM 可通过 compact 工具触发对话压缩
    5. 被动压缩：LLM 返回 context length error 时紧急裁剪
    """

    def __init__(self, client: Any = None, model: str = ""):
        """
        Args:
            client: AsyncLLMClient 实例，用于 LLM 摘要（可为 None，降级为纯文本回退）
            model: 模型名称
        """
        self._client = client
        self._model = model

    # ── 公开 API ──────────────────────────────────────────────────────────

    async def compact_message_window(
        self,
        messages: List[Dict[str, Any]],
        *,
        request_context: Optional[Dict[str, Any]] = None,
        max_messages: Optional[int] = None,
        summary_target_messages: int = 12,
        snip_max_messages: int = 50,
        token_threshold: Optional[int] = None,
    ) -> List[CompactEvent]:
        """每轮 ReAct 循环前调用，管理消息窗口大小。

        Args:
            messages: 当前消息历史（原地修改）
            request_context: 请求上下文（user_id, conv_id 等）
            max_messages: 保留的最大消息数（用于兼容旧调用）
            summary_target_messages: 触发摘要的消息数阈值
            snip_max_messages: 触发裁剪的消息数阈值
            token_threshold: Token 阈值（默认从环境变量读取）

        Returns:
            压缩事件列表
        """
        events: List[CompactEvent] = []

        # 检查是否启用
        if os.getenv("CONTEXT_BUILDER_ENABLED", "1").lower() not in ("1", "true", "yes"):
            return events

        # 清理 reasoning_content
        self._strip_reasoning_content(messages)

        # 策略 1：滑动窗口裁剪
        effective_snip = snip_max_messages
        if max_messages is not None and effective_snip < max_messages:
            effective_snip = max_messages

        snip_event = self._sliding_window(
            messages, max_messages=effective_snip
        )
        if snip_event is not None:
            events.append(snip_event)

        # 策略 2：Token 超阈值 → LLM 摘要
        threshold = token_threshold or self._default_token_threshold()
        approx_tokens = _estimate_messages_tokens(messages)

        if len(messages) > summary_target_messages and approx_tokens > threshold:
            before_messages = len(messages)
            before_chars = _message_chars(messages)
            omitted_count = await self._summary_compact(
                messages, max_messages=summary_target_messages
            )
            if omitted_count:
                events.append(CompactEvent(
                    stage="summary",
                    before_messages=before_messages,
                    after_messages=len(messages),
                    before_chars=before_chars,
                    after_chars=_message_chars(messages),
                    omitted_count=omitted_count,
                    detail="summary_compact",
                ))

        return events

    def reactive_compact(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int = 4,
    ) -> CompactEvent:
        """紧急压缩：LLM 返回 context length error 时调用。

        仅做极简裁剪，不调用 LLM（避免二次错误）。
        """
        self._strip_reasoning_content(messages)
        before = len(messages)
        before_chars = _message_chars(messages)

        if before <= max_messages:
            return CompactEvent(
                "reactive", before, len(messages),
                before_chars=before_chars, after_chars=before_chars
            )

        # 保留系统消息 + 最近 max_messages 条
        system_msgs = [m for m in messages if m.get("role") == "system"]
        non_system = [m for m in messages if m.get("role") != "system"]
        recent = non_system[-max_messages:] if len(non_system) > max_messages else non_system

        messages.clear()
        messages.extend(system_msgs)
        messages.extend(recent)

        if len(messages) < before:
            messages.insert(
                len(system_msgs),
                {
                    "role": "user",
                    "content": f"[上下文过长，已压缩中间 {before - len(messages)} 条历史消息]"
                }
            )

        after_chars = _message_chars(messages)
        event = CompactEvent(
            "reactive", before, len(messages),
            before_chars=before_chars, after_chars=after_chars,
            omitted_count=before - len(messages) + 1,
            detail="reactive_compact"
        )
        logger.info(
            "context.compact stage=%s before=%s after=%s omitted=%s",
            event.stage, event.before_count, event.after_count, event.omitted_count,
        )
        return event

    async def compact_history(
        self,
        messages: List[Dict[str, Any]],
        *,
        focus: str = "",
    ) -> None:
        """主动压缩：LLM 通过 compact 工具触发。

        将整个对话历史压缩为一条结构化摘要消息。
        """
        self._strip_reasoning_content(messages)
        summary = await self._structured_summary(messages, focus=focus)
        messages.clear()
        messages.append({"role": "user", "content": summary})

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _sliding_window(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int = 50,
    ) -> Optional[CompactEvent]:
        """滑动窗口裁剪：保留头部 N 条 + 尾部 N 条，中间替换为占位符。"""
        before = len(messages)
        if before <= max_messages:
            return None

        # 验证消息序列合法性
        ok, reason = _validate_function_call_sequence(messages)
        if not ok:
            logger.warning("context.sliding_window_skipped reason=%s", reason)
            return CompactEvent(
                "sliding_window", before, before,
                detail=f"invalid_sequence:{reason}"
            )

        # 原子跨度：assistant(tool_calls) + 对应的 tool 结果 视为一个不可分割单元
        spans = _build_atomic_spans(messages)

        # 如果单个 span 就超过预算，不裁剪（裁剪会破坏完整性）
        if any(end - start >= max_messages for start, end in spans):
            return CompactEvent(
                "sliding_window", before, before,
                detail="single_span_over_budget"
            )

        # 保留头部 + 尾部
        head_spans: List[Tuple[int, int]] = []
        head_count = 0
        for span in spans:
            span_len = span[1] - span[0]
            if head_count + span_len > min(3, max_messages - 2):
                break
            head_spans.append(span)
            head_count += span_len

        selected_tail: List[Tuple[int, int]] = []
        tail_count = 0
        head_span_set = set(head_spans)
        for span in reversed(spans):
            if span in head_span_set:
                break
            span_len = span[1] - span[0]
            if head_count + tail_count + span_len + 1 > max_messages:
                break
            selected_tail.append(span)
            tail_count += span_len
        selected_tail.reverse()

        selected = head_spans + selected_tail
        selected_indices = {(start, end) for start, end in selected}
        omitted_count = sum(
            end - start for start, end in spans
            if (start, end) not in selected_indices
        )
        if omitted_count <= 0:
            return None

        # 重组消息
        compacted: List[Dict[str, Any]] = []
        for start, end in head_spans:
            compacted.extend(messages[start:end])
        compacted.append({
            "role": "user",
            "content": f"[已压缩中间 {omitted_count} 条历史消息；当前任务关键信息保留在后续上下文中]",
        })
        for start, end in selected_tail:
            compacted.extend(messages[start:end])

        before_chars = _message_chars(messages)
        messages.clear()
        messages.extend(compacted)

        return CompactEvent(
            "sliding_window", before, len(messages),
            before_chars=before_chars, after_chars=_message_chars(messages),
            omitted_count=omitted_count, detail="sliding_window",
        )

    async def _summary_compact(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int,
    ) -> int:
        """LLM 摘要压缩：对超过阈值的中间消息做 LLM 摘要。"""
        ok, reason = _validate_function_call_sequence(messages)
        if not ok:
            logger.warning("context.summary_skipped reason=%s", reason)
            return 0

        before = len(messages)
        if before <= max_messages:
            return 0

        spans = _build_atomic_spans(messages)
        if len(spans) <= 2:
            return 0

        # 保留头部 1 个 span + 尾部最多 max_messages-1 个 span
        keep_head = [spans[0]]
        keep_tail: List[Tuple[int, int]] = []
        count = (keep_head[0][1] - keep_head[0][0]) + 1  # +1 for summary placeholder
        for span in reversed(spans[1:]):
            span_len = span[1] - span[0]
            if count + span_len > max_messages:
                break
            keep_tail.append(span)
            count += span_len
        keep_tail.reverse()

        selected = set(keep_head + keep_tail)
        omitted_spans = [span for span in spans if span not in selected]
        omitted_count = sum(end - start for start, end in omitted_spans)
        if omitted_count <= 0:
            return 0

        # 收集被省略的消息
        omitted_messages: List[Dict[str, Any]] = []
        for start, end in omitted_spans:
            omitted_messages.extend(messages[start:end])

        # LLM 摘要
        summary = await self._summarize_messages(omitted_messages, omitted_count=omitted_count)

        # 重组
        compacted: List[Dict[str, Any]] = []
        for start, end in keep_head:
            compacted.extend(messages[start:end])
        compacted.append({"role": "user", "content": summary})
        for start, end in keep_tail:
            compacted.extend(messages[start:end])

        messages.clear()
        messages.extend(compacted)
        logger.info(
            "context.summary_compact before=%s after=%s omitted=%s",
            before, len(messages), omitted_count,
        )
        return omitted_count

    async def _summarize_messages(
        self,
        messages: List[Dict[str, Any]],
        *,
        omitted_count: int,
    ) -> str:
        """用 LLM 将消息列表压缩为结构化摘要。"""
        fallback = f"[已省略中间 {omitted_count} 条历史消息]"

        summarize_enabled = os.getenv("WINDOW_SUMMARIZE_ENABLED", "1").lower() not in ("0", "false", "no")
        if not summarize_enabled or self._client is None:
            return fallback

        text = "\n".join(
            str(m.get("content") or "") for m in messages if m.get("content")
        )
        if not text.strip():
            return fallback

        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=300,
                temperature=0.0,
                messages=[{
                    "role": "user",
                    "content": (
                        "用结构化要点总结以下被压缩的对话和工具观察，保留用户目标、"
                        "关键事实、待办事项和 persisted ref：\n"
                        f"{text[:4000]}"
                    ),
                }],
            )
            summary_text = resp.content[0].text.strip()
            if summary_text:
                return f"[中间步骤摘要]\n{summary_text}"
        except Exception as ex:
            logger.warning("context.summary_llm_failed reason=%s", ex)

        return fallback

    async def _structured_summary(
        self,
        messages: List[Dict[str, Any]],
        *,
        focus: str = "",
    ) -> str:
        """LLM 驱动的结构化对话摘要（用于主动 compact）。"""
        fallback = self._local_structured_summary(messages, focus=focus)
        if self._client is None:
            return fallback

        text = "\n".join(
            str(m.get("content") or "") for m in messages if m.get("content")
        )
        if not text.strip():
            return fallback

        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=600,
                temperature=0.0,
                messages=[{
                    "role": "user",
                    "content": (
                        "Summarize this conversation for future continuation. Keep goals, constraints, "
                        "important findings, persisted refs, and remaining work.\n"
                        f"Focus: {focus or 'current task'}\n\n{text[:6000]}"
                    ),
                }],
            )
            summary = resp.content[0].text.strip()
            if summary:
                return f"[Conversation compacted]\n{summary}"
        except Exception as ex:
            logger.warning("context.structured_summary_llm_failed reason=%s", ex)

        return fallback

    @staticmethod
    def _local_structured_summary(
        messages: List[Dict[str, Any]],
        *,
        focus: str = "",
    ) -> str:
        """纯文本回退：从消息中提取关键信息构成摘要。"""
        recent = [
            " ".join(str(msg.get("content") or "").split())[:300]
            for msg in messages[-6:]
            if msg.get("content")
        ]
        refs = []
        for msg in messages:
            content = str(msg.get("content") or "")
            if "tool_result://" in content:
                refs.append(
                    content[content.find("tool_result://"):].split('"')[0].split()[0]
                )
        return (
            "[Conversation compacted]\n"
            f"Goal:\n{focus or 'Continue the current user request.'}\n\n"
            "Important findings:\n"
            + "\n".join(f"- {item}" for item in recent[:4])
            + "\n\nPersisted outputs:\n"
            + ("\n".join(f"- {ref}" for ref in refs[:8]) if refs else "- None")
            + "\n\nRemaining work:\n- Continue from the latest user-facing task.\n"
            "Constraints:\n- Preserve function-calling message legality and use read_tool_result for persisted refs."
        )

    @staticmethod
    def _strip_reasoning_content(messages: List[Dict[str, Any]]) -> None:
        for msg in messages:
            if isinstance(msg, dict):
                msg.pop("reasoning_content", None)

    @staticmethod
    def build_agent_context_package(
        *,
        task: str,
        role: str = "general",
        conversation_history: str = "",
        evidence_chunks: Optional[List[str]] = None,
        agent_memories: Optional[List[Dict[str, Any]]] = None,
        upstream_results: Optional[List[Dict[str, Any]]] = None,
        system_prompt_text: str = "",
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
        scratchpad_refs: Optional[Dict[str, Any]] = None,
        feature_flags: Optional[Dict[str, bool]] = None,
    ):
        """构建结构化的 AgentContextPackage（Phase 1 统一入口）。

        委托 agents/context_package.build_context_package()，不替换现有压缩能力。
        """
        from agents.context_package import build_context_package as _build
        return _build(
            task=task,
            role=role,
            conversation_history=conversation_history,
            evidence_chunks=evidence_chunks,
            agent_memories=agent_memories,
            upstream_results=upstream_results,
            system_prompt_text=system_prompt_text,
            allowed_doc_ids=allowed_doc_ids,
            allowed_media_ids=allowed_media_ids,
            scratchpad_refs=scratchpad_refs,
            feature_flags=feature_flags,
        )

    @staticmethod
    def _default_token_threshold() -> int:
        return _env_int("CONTEXT_TOKEN_THRESHOLD", 50000)


# ── 消息序列验证（原子跨度） ─────────────────────────────────────────────────

def _assistant_tool_call_ids(msg: Dict[str, Any]) -> List[str]:
    """提取 assistant 消息中的 tool_call id 列表。"""
    if msg.get("role") != "assistant":
        return []
    return [
        str(tool_call.get("id") or "")
        for tool_call in (msg.get("tool_calls") or [])
        if tool_call.get("id")
    ]


def _build_atomic_spans(messages: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """构建不可分割的原子消息跨度。

    assistant(tool_calls) + 对应的 tool 结果 = 一个原子 span。
    普通消息每条一个 span。
    """
    spans: List[Tuple[int, int]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        call_ids = _assistant_tool_call_ids(msg)
        if call_ids:
            expected = set(call_ids)
            j = i + 1
            seen = set()
            while j < len(messages) and messages[j].get("role") == "tool":
                tool_call_id = str(messages[j].get("tool_call_id") or "")
                if tool_call_id in expected:
                    seen.add(tool_call_id)
                    j += 1
                    continue
                break
            spans.append((i, j))
            i = j
            continue
        spans.append((i, i + 1))
        i += 1
    return spans


def _validate_function_call_sequence(
    messages: List[Dict[str, Any]],
) -> Tuple[bool, str]:
    """验证 function calling 消息序列的合法性。

    规则：
    - 每个 assistant 的 tool_calls 后面必须紧跟对应的 tool 结果消息
    - tool 消息不能孤立出现（必须有前置的 assistant tool_calls）

    Returns:
        (合法, 错误描述)
    """
    pending: List[str] = []
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if pending and role != "tool":
            return False, f"assistant_tool_calls_missing_results_at_{idx}"
        if role == "assistant" and msg.get("tool_calls"):
            pending = _assistant_tool_call_ids(msg)
            if not pending:
                return False, f"assistant_tool_calls_missing_ids_at_{idx}"
            continue
        if role == "tool":
            tool_call_id = str(msg.get("tool_call_id") or "")
            if not pending:
                return False, f"orphan_tool_at_{idx}"
            if tool_call_id not in pending:
                return False, f"unexpected_tool_call_id_at_{idx}"
            pending.remove(tool_call_id)
    if pending:
        return False, "assistant_tool_calls_missing_results_at_end"
    return True, ""
