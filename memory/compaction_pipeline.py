"""
CompactionPipeline — 统一记忆压缩管线

对照 MEMORY_SIMPLIFICATION_PLAN.md Phase S2 (R-S02)：
将 memory/conversation_memory.py 中分散的压缩逻辑（_compress、
archive_session_to_agent_memory）和 agents/context_builder.py 的
窗口级压缩统一为一个入口。

三级压缩，互不重叠：
  Level A — 消息窗口滑动（纯规则，不调 LLM，触发阈值 12 条）
  Level B — LLM 摘要压缩（触发阈值 15 条，等价于原 _compress()）
  Level C — 会话结束归档（外部显式调用，等价于原 archive_session_to_agent_memory()）
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from memory.config import MemoryConfig

if TYPE_CHECKING:
    from memory.conversation_memory import MemoryManager

logger = logging.getLogger(__name__)


class CompactionLevel(Enum):
    A = "window_slide"     # 消息窗口滑动
    B = "llm_summary"      # LLM 摘要压缩
    C = "session_archive"  # 会话结束归档


@dataclass
class CompactionEvent:
    """压缩事件数据类。"""
    level: CompactionLevel
    user_id: str
    conv_id: str
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    messages_processed: int = 0
    summary_generated: bool = False
    summary_length: int = 0
    error: Optional[str] = None


class CompactionPipeline:
    """统一压缩管线。三种压缩 Level 互不重叠。

    设计原则：
      - 不直接操作 ChromaDB/Redis/关系库 —— 通过 MemoryManager 的公开方法完成 I/O
      - Level A/B 在 add_message() 中自动触发，Level C 在会话结束时外部调用
      - 每个 Level 返回 CompactionEvent 供观测和调试
    """

    SUMMARY_TARGET_MESSAGES = 12  # Level A 触发阈值
    STM_COMPRESS_AT = 12          # Backward-compatible class default

    def __init__(
        self,
        memory_manager: "MemoryManager",
        config: Optional[MemoryConfig] = None,
    ):
        self._mm = memory_manager
        self._config = config or getattr(memory_manager, "config", None) or MemoryConfig.from_env()
        self.SUMMARY_TARGET_MESSAGES = self._config.summary_target_messages
        self.STM_COMPRESS_AT = self._config.stm_compress_at

    # ── Level A：消息窗口滑动 ───────────────────────────────────────────

    async def run_level_a(
        self, user_id: str, conv_id: str, message_count: int
    ) -> CompactionEvent:
        """Level A: 消息窗口滑动。

        当消息数超过 SUMMARY_TARGET_MESSAGES（12 条）时触发。
        纯规则操作，不调用 LLM。保留最近 N 轮原文，其余丢弃。

        注：当前 agents/context_builder.py 已实现滑动窗口逻辑，
        本方法提供统一入口和事件记录，实际窗口管理仍由 ContextBuilder 执行。
        """
        event = CompactionEvent(
            level=CompactionLevel.A,
            user_id=user_id,
            conv_id=conv_id,
            messages_processed=message_count,
        )
        target = self._config.summary_target_messages
        if message_count > target:
            # 只记录事件，实际窗口管理由 ContextBuilder 执行
            event.summary_generated = True
            logger.debug(
                "compaction.level_a triggered user=%s conv=%s total=%d target=%d",
                user_id, conv_id, message_count, target,
            )
        return event

    # ── Level B：LLM 摘要压缩 ───────────────────────────────────────────

    async def run_level_b(
        self, user_id: str, conv_id: str
    ) -> CompactionEvent:
        """Level B: LLM 摘要压缩。

        当消息数 >= MemoryConfig.stm_compress_at 时触发。
        等价于原 MemoryManager._compress()：
          1. 用 LLM 对旧消息生成摘要
          2. 摘要存 Redis（追加旧摘要）
          3. 旧消息存入情景记忆（ChromaDB episodic）
          4. 短期记忆只保留 MemoryConfig.max_recent_messages 条
        """
        event = CompactionEvent(
            level=CompactionLevel.B,
            user_id=user_id,
            conv_id=conv_id,
        )

        messages = await self._mm.get_short_term_messages(user_id, conv_id)
        event.messages_processed = len(messages)
        if len(messages) < self._config.stm_compress_at:
            return event

        keep_count = self._config.max_recent_messages
        to_compress = messages[:-keep_count]
        keep = messages[-keep_count:]

        # LLM 摘要
        text = self._mm._safe_text(
            "\n".join(f"{m.role.value}: {m.content}" for m in to_compress)
        )
        summary_input = self._mm._maybe_optimize_history_summary_text(text)
        prompt = self._mm._safe_text(f"用 2-3 句话总结以下对话的关键信息：\n{summary_input}")
        try:
            from core.llm_client import AsyncLLMClient
            resp = await self._mm._client.messages.create(
                model=self._mm._model,
                max_tokens=256,
                temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            summary = self._mm._safe_text(resp.content[0].text).strip()
        except Exception:
            summary = f"对话包含 {len(to_compress)} 条消息（摘要生成失败）"

        # 存摘要到 Redis
        skey = self._mm._summary_key(user_id, conv_id)
        old_summary = self._mm._redis.get(skey) or ""
        new_summary = self._mm._safe_text(f"{old_summary}\n{summary}").strip()
        self._mm._redis.setex(skey, 86400, new_summary)

        # 旧消息存入情景记忆
        related_doc_id = next(
            (
                str((m.metadata or {}).get("doc_id") or "").strip()
                for m in to_compress
                if str((m.metadata or {}).get("doc_id") or "").strip()
            ),
            "",
        )
        tenant_id = next(
            (
                str((m.metadata or {}).get("tenant_id") or "").strip()
                for m in to_compress
                if str((m.metadata or {}).get("tenant_id") or "").strip()
            ),
            "default",
        )
        await self._mm._store_episodic(
            user_id, conv_id,
            summary=summary,
            source_message_range=f"0-{len(to_compress) - 1}",
            message_count=len(to_compress),
            doc_id=related_doc_id or None,
            tenant_id=tenant_id,
        )

        # 重置短期记忆为最近 5 条
        key = self._mm._stm_key(user_id, conv_id)
        self._mm._redis.delete(key)
        for m in reversed(keep):
            self._mm._redis.lpush(key, json.dumps({
                "role": m.role.value,
                "content": m.content,
                "ts": m.timestamp.isoformat(),
                "metadata": m.metadata,
            }))
        self._mm._redis.expire(key, 86400)

        event.summary_generated = True
        event.summary_length = len(summary)
        logger.info(
            "compaction.level_b user=%s conv=%s messages=%d summary_chars=%d",
            user_id, conv_id, len(to_compress), len(summary),
        )
        return event

    # ── Level C：会话结束归档 ───────────────────────────────────────────

    async def run_level_c(
        self, user_id: str, conv_id: str, doc_id: Optional[str] = None
    ) -> CompactionEvent:
        """Level C: 会话结束归档。

        在会话结束时显式调用。等价于原 MemoryManager.archive_session_to_agent_memory()：
          1. 从关系型权威日志读取全量消息（生产 MySQL）
          2. 规则过滤（trivial 跳过）
          3. 幂等检查
          4. LLM 价值评分
          5. LLM 提取关键结论并写入 Agent Memory
        """
        event = CompactionEvent(
            level=CompactionLevel.C,
            user_id=user_id,
            conv_id=conv_id,
        )

        agent_memory_store = getattr(self._mm, '_agent_memory_store', None)
        if agent_memory_store is None:
            event.error = "agent_memory_store not configured"
            return event

        try:
            await self._mm.archive_session_to_agent_memory(
                agent_memory_store=agent_memory_store,
                user_id=user_id,
                conv_id=conv_id,
                doc_id=doc_id,
            )
            event.summary_generated = True
            logger.info(
                "compaction.level_c user=%s conv=%s doc=%s completed",
                user_id, conv_id, doc_id or "none",
            )
        except Exception as ex:
            event.error = str(ex)[:200]
            logger.warning(
                "compaction.level_c user=%s conv=%s error=%s",
                user_id, conv_id, ex,
            )

        return event
