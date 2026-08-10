from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Optional

from .models import TraceEvent, UnifiedTrace


class TraceNormalizer:
    """Convert provider and legacy ReAct traces into the eval-owned trace contract."""

    @classmethod
    def normalize(
        cls,
        case_id: str,
        raw_events: Iterable[Mapping[str, Any]],
        *,
        final_answer: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> UnifiedTrace:
        events: list[TraceEvent] = []
        pending_calls: dict[str, str] = {}
        next_call_number = 1

        for raw in raw_events:
            raw_type = str(raw.get("type") or "").lower()
            if "tool_name" in raw and not raw_type:
                # agents.react_executor.ToolTrace serialized form.
                call_id = str(raw.get("id") or f"call_{next_call_number}")
                next_call_number += 1
                tool = str(raw.get("tool_name") or "")
                events.append(TraceEvent(
                    type="tool_call",
                    sequence=len(events),
                    call_id=call_id,
                    tool=tool,
                    arguments=dict(raw.get("params") or {}),
                ))
                events.append(TraceEvent(
                    type="tool_result",
                    sequence=len(events),
                    call_id=call_id,
                    tool=tool,
                    status="success" if bool(raw.get("success")) else "error",
                    result=raw.get("result_data", raw.get("observation")),
                    error=str(raw.get("error") or ""),
                    latency_ms=float(raw.get("latency_ms") or 0.0),
                ))
                continue

            if raw_type in {"tool_call", "function_call", "tool_use"}:
                function = raw.get("function") if isinstance(raw.get("function"), Mapping) else {}
                call_id = str(
                    raw.get("call_id")
                    or raw.get("tool_call_id")
                    or raw.get("id")
                    or f"call_{next_call_number}"
                )
                next_call_number += 1
                tool = str(raw.get("tool") or raw.get("name") or function.get("name") or "")
                arguments = raw.get("arguments", function.get("arguments", {}))
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {"_raw": arguments}
                events.append(TraceEvent(
                    type="tool_call",
                    sequence=len(events),
                    call_id=call_id,
                    tool=tool,
                    arguments=dict(arguments or {}),
                ))
                pending_calls[call_id] = tool
                continue

            if raw_type in {"tool_result", "function_call_output", "tool_output"}:
                call_id = str(raw.get("call_id") or raw.get("tool_call_id") or raw.get("id") or "")
                tool = str(raw.get("tool") or raw.get("name") or pending_calls.get(call_id) or "")
                status = str(raw.get("status") or "")
                if not status:
                    status = "error" if raw.get("error") else "success"
                events.append(TraceEvent(
                    type="tool_result",
                    sequence=len(events),
                    call_id=call_id,
                    tool=tool,
                    status=status,
                    result=raw.get("result", raw.get("output")),
                    error_type=str(raw.get("error_type") or ""),
                    error=str(raw.get("error") or ""),
                    latency_ms=float(raw.get("latency_ms") or 0.0),
                ))
                continue

            if raw_type in {"clarification", "ask_user"}:
                events.append(TraceEvent(
                    type="clarification",
                    sequence=len(events),
                    content=str(raw.get("content") or raw.get("question") or ""),
                    missing_fields=[str(item) for item in (raw.get("missing_fields") or ())],
                ))
                continue

            if raw_type in {"final_answer", "message", "output_text"}:
                content = str(raw.get("content") or raw.get("text") or "")
                if content:
                    events.append(TraceEvent(
                        type="final_answer",
                        sequence=len(events),
                        content=content,
                    ))

        if final_answer and not any(event.type == "final_answer" for event in events):
            events.append(TraceEvent(type="final_answer", sequence=len(events), content=final_answer))
        return UnifiedTrace(case_id=case_id, events=events, metadata=dict(metadata or {}))

    @classmethod
    def from_react_traces(
        cls,
        case_id: str,
        traces: Iterable[Any],
        *,
        final_answer: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> UnifiedTrace:
        raw = [item.to_dict() if hasattr(item, "to_dict") else dict(item) for item in traces]
        return cls.normalize(case_id, raw, final_answer=final_answer, metadata=metadata)
