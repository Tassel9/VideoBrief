"""Default lifecycle middleware used by BaseAgent."""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def make_large_output_observer(threshold_bytes: int = 100_000):
    async def _observer(tool_name: str, result: Any = None, **_: Any) -> None:
        output = getattr(result, "data", result)
        size = len(str(output).encode("utf-8"))
        if size > threshold_bytes:
            logger.warning("tool.large_output tool=%s size=%d", tool_name, size)

    return _observer


def make_tool_call_summary_observer():
    async def _observer(request: Any = None, traces: Optional[list] = None, **_: Any) -> None:
        tool_count = len([
            trace for trace in (traces or [])
            if getattr(trace, "tool_name", "")
        ])
        logger.info(
            "agent.tool_summary request_id=%s tool_calls=%d",
            getattr(request, "request_id", ""),
            tool_count,
        )
        return None

    return _observer


def _truncate_chars(text: str, max_tokens: int) -> str:
    if not text:
        return ""
    max_chars = max(1, max_tokens * 4)
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n..."


def make_context_middleware(max_tokens: int = 500):
    async def _middleware(agent_type: str, request: Any = None, **_: Any) -> Optional[str]:
        parts = []
        doc_id = getattr(request, "doc_id", None)
        file_type = getattr(request, "file_type", None)
        if doc_id:
            line = f"[当前文档]\ndoc_id={doc_id}"
            if file_type:
                line += f"\nfile_type={file_type}"
            parts.append(line)

        try:
            from agents.skill_scanner import SKILL_REGISTRY

            catalog = SKILL_REGISTRY.l1_catalog_for_agent(agent_type)
            if catalog:
                parts.append(str(catalog))
        except Exception:
            pass

        text = "\n\n".join(part for part in parts if part)
        return _truncate_chars(text, max_tokens) if text else None

    return _middleware
