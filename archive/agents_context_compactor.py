from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.tool_result_store import (
    format_persisted_output,
    max_tool_result_chars,
    normalize_tool_result_text,
    persist_tool_result,
    tool_result_persist_enabled,
)
from core.context_optimizer import ContextOptimizer
from core.compaction_learner import get_compaction_learner

logger = logging.getLogger(__name__)


class ContextLengthExceededError(Exception):
    """Raised when prompt/context length recovery budget is exhausted."""


@dataclass
class CompactEvent:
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


def _message_chars(messages: List[Dict[str, Any]]) -> int:
    return sum(len(str(msg.get("content") or "")) for msg in messages)


class ContextCompactor:
    """Bounded message-window compaction for OpenAI-style ReAct loops."""

    def __init__(self, client: Any = None, model: str = ""):
        self._client = client
        self._model = model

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
        events: List[CompactEvent] = []
        self._strip_reasoning_content(messages)
        if os.getenv("CONTEXT_COMPACTION_PIPELINE_ENABLED", "1").lower() not in ("1", "true", "yes"):
            return events

        learner = get_compaction_learner()

        budget_event = self.tool_result_budget(messages, request_context=request_context)
        if budget_event is not None:
            events.append(budget_event)
            learner.track_step(budget=True)

        if max_messages is not None and snip_max_messages < max_messages:
            snip_max_messages = max_messages
        snip_event = self.snip_compact(messages, max_messages=snip_max_messages)
        if snip_event is not None:
            events.append(snip_event)
            learner.track_step(snip=True)

        before_chars = _message_chars(messages)
        self._micro_compact_tool_results(messages)
        after_chars = _message_chars(messages)
        if after_chars < before_chars:
            events.append(CompactEvent(
                "L2",
                len(messages),
                len(messages),
                before_chars=before_chars,
                after_chars=after_chars,
                detail="micro_compact_tool_results",
            ))
            learner.track_step(micro=True)

        threshold = token_threshold if token_threshold is not None else self._default_token_threshold()
        approx_tokens = max(1, _message_chars(messages) // 4)
        if approx_tokens > threshold:
            headroom_event = self.headroom_optimize_messages(messages)
            if headroom_event is not None:
                events.append(headroom_event)
                approx_tokens = max(1, _message_chars(messages) // 4)
                detail = headroom_event.detail or ""
                if "noop" in detail.lower() or "skipped" in detail.lower():
                    learner.track_step(headroom_noop=True)
                else:
                    learner.track_step(headroom=True)
                if "lw:" in detail.lower():
                    learner.track_step(lightweight=True)
        if len(messages) > summary_target_messages and approx_tokens > threshold:
            before_messages = len(messages)
            before_chars = _message_chars(messages)
            omitted_count = await self._summary_compact(
                messages,
                max_messages=summary_target_messages,
            )
            if omitted_count:
                events.append(CompactEvent(
                    "L4",
                    before_messages,
                    len(messages),
                    before_chars=before_chars,
                    after_chars=_message_chars(messages),
                    omitted_count=omitted_count,
                    detail="summary_compact",
                ))
                learner.track_step(summary=True)
        return events

    def headroom_optimize_messages(self, messages: List[Dict[str, Any]]) -> Optional[CompactEvent]:
        optimizer = ContextOptimizer()
        if not optimizer.config.enabled:
            return None
        before_messages = len(messages)
        before_chars = _message_chars(messages)
        ok, reason = self._validate_function_call_sequence(messages)
        if not ok:
            return CompactEvent(
                "L2.5",
                before_messages,
                before_messages,
                before_chars=before_chars,
                after_chars=before_chars,
                detail=f"headroom_skipped_invalid_sequence:{reason}",
            )

        result = optimizer.optimize_messages(
            messages,
            object_type="message_window",
            model=self._model,
            protect_recent=optimizer.config.protect_recent,
            metadata={"stage": "L2.5"},
        )
        if not result.enabled and result.reason == "disabled":
            return None
        if result.used_compressed and result.optimized_messages is not None:
            messages.clear()
            messages.extend(result.optimized_messages)
        return CompactEvent(
            "L2.5",
            before_messages,
            len(messages),
            before_chars=before_chars,
            after_chars=_message_chars(messages),
            detail=(
                f"headroom_{result.reason};"
                f"saved_tokens={result.saved_tokens or 0};"
                f"mode={result.mode}"
            ),
        )

    def tool_result_budget(
        self,
        messages: List[Dict[str, Any]],
        *,
        request_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[CompactEvent]:
        if not tool_result_persist_enabled():
            return None
        budget_bytes = self._env_int("TOOL_RESULT_BUDGET_BYTES", max_tool_result_chars() * 4)
        tool_messages = [
            (idx, str(msg.get("content") or ""))
            for idx, msg in enumerate(messages)
            if msg.get("role") == "tool" and "<persisted-output" not in str(msg.get("content") or "")
        ]
        total_bytes = sum(len(content.encode("utf-8")) for _idx, content in tool_messages)
        if total_bytes <= budget_bytes:
            return None

        context = dict(request_context or {})
        if not (context.get("request_id") and context.get("user_id") and context.get("conv_id")):
            logger.warning("context.tool_result_budget_skipped reason=missing_request_context")
            return None

        before_chars = _message_chars(messages)
        call_tool_names = self._tool_call_name_map(messages)
        omitted = 0
        current_bytes = total_bytes
        for idx, content in sorted(
            tool_messages,
            key=lambda item: (
                0 if messages[item[0]].get("_skill_content") else 1,
                len(item[1].encode("utf-8")),
            ),
            reverse=True,
        ):
            if current_bytes <= budget_bytes:
                break
            msg = messages[idx]
            tool_call_id = str(msg.get("tool_call_id") or f"synthetic_{idx}")
            tool_name = call_tool_names.get(tool_call_id, "unknown_tool")
            try:
                item = persist_tool_result(
                    content,
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    request_id=str(context.get("request_id") or ""),
                    user_id=str(context.get("user_id") or ""),
                    conv_id=str(context.get("conv_id") or ""),
                    session_key=str(context.get("session_key") or ""),
                )
                messages[idx]["content"] = format_persisted_output(item)
                current_bytes -= len(content.encode("utf-8"))
                current_bytes += len(str(messages[idx]["content"]).encode("utf-8"))
                omitted += 1
            except Exception as ex:
                logger.warning("context.tool_result_budget_persist_failed tool=%s reason=%s", tool_name, ex)

        if omitted == 0:
            return None
        return CompactEvent(
            "L3",
            len(messages),
            len(messages),
            before_chars=before_chars,
            after_chars=_message_chars(messages),
            omitted_count=omitted,
            detail="tool_result_budget",
        )

    def snip_compact(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int = 50,
        placeholder: Optional[str] = None,
    ) -> Optional[CompactEvent]:
        self._strip_reasoning_content(messages)
        before = len(messages)
        if before <= max_messages:
            return None
        ok, reason = self._validate_function_call_sequence(messages)
        if not ok:
            logger.warning("context.snip_skipped reason=%s", reason)
            return CompactEvent("L1", before, before, detail=f"invalid_existing_sequence:{reason}")

        spans = self._build_atomic_spans(messages)
        if any(end - start >= max_messages for start, end in spans):
            return CompactEvent("L1", before, before, detail="single_span_over_budget")

        placeholder_msg = {
            "role": "user",
            "content": placeholder or "[已压缩中间历史消息；当前任务关键信息保留在后续上下文中]",
        }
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
        omitted_count = sum(end - start for start, end in spans if (start, end) not in selected_indices)
        if omitted_count <= 0:
            return None

        compacted: List[Dict[str, Any]] = []
        for start, end in head_spans:
            compacted.extend(messages[start:end])
        compacted.append({
            "role": "user",
            "content": placeholder_msg["content"].replace("历史消息", f"{omitted_count} 条历史消息"),
        })
        for start, end in selected_tail:
            compacted.extend(messages[start:end])

        before_chars = _message_chars(messages)
        messages.clear()
        messages.extend(compacted)
        return CompactEvent(
            "L1",
            before,
            len(messages),
            before_chars=before_chars,
            after_chars=_message_chars(messages),
            omitted_count=omitted_count,
            detail="snip_compact",
        )

    def reactive_compact(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int = 4,
    ) -> CompactEvent:
        self._strip_reasoning_content(messages)
        self._write_transcript(messages, reason="reactive_compact")
        before = len(messages)
        if before <= max_messages:
            return CompactEvent("L4", before, len(messages), before_chars=_message_chars(messages), after_chars=_message_chars(messages))

        event = self.snip_compact(
            messages,
            max_messages=max_messages,
            placeholder="[上下文过长，已压缩中间历史消息]",
        )
        if event is None:
            event = CompactEvent("L4", before, len(messages), omitted_count=0, detail="reactive_noop")
        else:
            event.stage = "L4"
            event.detail = "reactive_compact"
        logger.info(
            "context.compact stage=%s before_messages=%s after_messages=%s before_chars=%s after_chars=%s omitted=%s",
            event.stage,
            event.before_messages,
            event.after_messages,
            event.before_chars,
            event.after_chars,
            event.omitted_count,
        )
        return event

    async def compact_history(
        self,
        messages: List[Dict[str, Any]],
        *,
        focus: str = "",
        summary_target_messages: int = 1,
    ) -> None:
        self._strip_reasoning_content(messages)
        self._write_transcript(messages, reason="active_compact")
        summary = await self._structured_summary(messages, focus=focus)
        messages.clear()
        messages.append({"role": "user", "content": summary})

    @staticmethod
    def _strip_reasoning_content(messages: List[Dict[str, Any]]) -> None:
        for msg in messages:
            if isinstance(msg, dict):
                msg.pop("reasoning_content", None)

    @staticmethod
    def _assistant_tool_call_ids(msg: Dict[str, Any]) -> List[str]:
        if msg.get("role") != "assistant":
            return []
        return [
            str(tool_call.get("id") or "")
            for tool_call in (msg.get("tool_calls") or [])
            if tool_call.get("id")
        ]

    @classmethod
    def _build_atomic_spans(cls, messages: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
        spans: List[Tuple[int, int]] = []
        i = 0
        while i < len(messages):
            msg = messages[i]
            call_ids = cls._assistant_tool_call_ids(msg)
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

    @classmethod
    def _validate_function_call_sequence(cls, messages: List[Dict[str, Any]]) -> Tuple[bool, str]:
        pending: List[str] = []
        for idx, msg in enumerate(messages):
            role = msg.get("role")
            if pending and role != "tool":
                return False, f"assistant_tool_calls_missing_results_at_{idx}"
            if role == "assistant" and msg.get("tool_calls"):
                pending = cls._assistant_tool_call_ids(msg)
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

    @staticmethod
    def _tool_call_name_map(messages: List[Dict[str, Any]]) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for msg in messages:
            if msg.get("role") != "assistant":
                continue
            for tool_call in msg.get("tool_calls") or []:
                function = tool_call.get("function") or {}
                call_id = str(tool_call.get("id") or "")
                if call_id:
                    result[call_id] = str(function.get("name") or "")
        return result

    @staticmethod
    def _micro_compact_tool_results(messages: List[Dict[str, Any]]) -> None:
        keep_recent = ContextCompactor._env_int("MICRO_COMPACT_KEEP_RECENT", 3)
        tool_indices = [idx for idx, msg in enumerate(messages) if msg.get("role") == "tool"]
        keep = set(tool_indices[-keep_recent:]) if keep_recent > 0 else set()
        load_skill_ids = {
            tool_call.get("id")
            for msg in messages
            if msg.get("role") == "assistant"
            for tool_call in (msg.get("tool_calls") or [])
            if (tool_call.get("function") or {}).get("name") == "load_skill"
        }
        for idx in tool_indices:
            if idx in keep:
                continue
            msg = messages[idx]
            if msg.get("tool_call_id") in load_skill_ids:
                continue
            content = str(msg.get("content") or "")
            if "<persisted-output" in content:
                msg["content"] = ContextCompactor._compact_persisted_output(content)
            else:
                msg["content"] = "[早期工具结果已压缩；工具结果已微压缩，如需完整内容请重新执行工具]"

    @staticmethod
    def _compact_persisted_output(content: str) -> str:
        first_line = content.splitlines()[0] if content.splitlines() else content
        if not first_line.startswith("<persisted-output"):
            return content
        return f"{first_line}\nPreview compacted. Use read_tool_result(ref=...) if needed.\n</persisted-output>"

    async def _summary_compact(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_messages: int,
    ) -> int:
        ok, reason = self._validate_function_call_sequence(messages)
        if not ok:
            logger.warning("context.summary_skipped reason=%s", reason)
            return 0
        self._write_transcript(messages, reason="summary_compact")
        before = len(messages)
        if before <= max_messages:
            return 0

        spans = self._build_atomic_spans(messages)
        if len(spans) <= 2:
            return 0
        keep_head = [spans[0]]
        keep_tail: List[Tuple[int, int]] = []
        count = (keep_head[0][1] - keep_head[0][0]) + 1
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

        omitted_messages: List[Dict[str, Any]] = []
        for start, end in omitted_spans:
            omitted_messages.extend(messages[start:end])
        summary = await self._summarize_messages(omitted_messages, omitted_count=omitted_count)
        compacted: List[Dict[str, Any]] = []
        for start, end in keep_head:
            compacted.extend(messages[start:end])
        compacted.append({"role": "user", "content": summary})
        for start, end in keep_tail:
            compacted.extend(messages[start:end])
        messages.clear()
        messages.extend(compacted)
        logger.info(
            "context.compact stage=L4 before_messages=%s after_messages=%s omitted=%s",
            before,
            len(messages),
            omitted_count,
        )
        return omitted_count

    async def _summarize_messages(self, messages: List[Dict[str, Any]], *, omitted_count: int) -> str:
        summary = f"[已省略中间 {omitted_count} 条历史消息]"
        summarize_enabled = os.getenv("WINDOW_SUMMARIZE_ENABLED", "1").lower() not in ("0", "false", "no")
        if not summarize_enabled or self._client is None:
            return summary
        text = "\n".join(str(m.get("content") or "") for m in messages if m.get("content"))
        if not text.strip():
            return summary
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
        return summary

    async def _structured_summary(self, messages: List[Dict[str, Any]], *, focus: str = "") -> str:
        fallback = self._local_structured_summary(messages, focus=focus)
        if self._client is None:
            return fallback
        text = "\n".join(str(m.get("content") or "") for m in messages if m.get("content"))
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
            logger.warning("context.active_compact_llm_failed reason=%s", ex)
        return fallback

    @staticmethod
    def _local_structured_summary(messages: List[Dict[str, Any]], *, focus: str = "") -> str:
        recent = [
            " ".join(str(msg.get("content") or "").split())[:300]
            for msg in messages[-6:]
            if msg.get("content")
        ]
        refs = []
        for msg in messages:
            content = str(msg.get("content") or "")
            if "tool_result://" in content:
                refs.append(content[content.find("tool_result://") :].split('"')[0].split()[0])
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

    def _write_transcript(self, messages: List[Dict[str, Any]], *, reason: str = "") -> Optional[Path]:
        try:
            root = Path(os.getenv("TRANSCRIPT_DIR", "logs/transcripts"))
            root.mkdir(parents=True, exist_ok=True)
            path = root / f"transcript_{time.time_ns()}_{uuid.uuid4().hex[:8]}.jsonl"
            with path.open("w", encoding="utf-8") as f:
                for msg in messages:
                    f.write(json.dumps(msg, ensure_ascii=False, default=str) + "\n")
            logger.info("context.transcript_saved path=%s messages=%s reason=%s", path.name, len(messages), reason)
            return path
        except Exception as ex:
            logger.warning("context.transcript_write_failed reason=%s", ex)
            return None

    @staticmethod
    def _default_token_threshold() -> int:
        return ContextCompactor._env_int("COMPACT_TOKEN_THRESHOLD", 50000)

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except (TypeError, ValueError):
            return default
