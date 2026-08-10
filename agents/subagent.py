from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from agents.base import Request
from agents.types import AgentType
from mcp.tool_manager import ToolContext, safe_tool_result

logger = logging.getLogger(__name__)


SUBAGENT_DEFAULT_ALLOWED_TOOLS = frozenset({
    "doc_search",
    "knowledge_search",
    "agent_memory_search",
    "read_document",
    "list_documents",
})
SUBAGENT_PROFILE_EXTRA_TOOLS = {
    "review": frozenset({"doc_proofread"}),
}
SUBAGENT_DENIED_TOOLS = frozenset({
    "task",
    "spawn_subagent",
    "write_document",
    "edit_document",
    "export_document",
    "doc_summarize",
    "doc_keywords",
})
SUBAGENT_PROFILE_AGENT_TYPE = {
    "research": AgentType.GENERAL,
    "general": AgentType.GENERAL,
    "technical": AgentType.TECHNICAL,
    "review": AgentType.REVIEW,
}
SUBAGENT_CACHEABLE_TOOLS = frozenset({
    "doc_search",
    "knowledge_search",
    "agent_memory_search",
    "read_document",
    "list_documents",
    "web_search",
})
SUBAGENT_PARENT_CACHE_KEY = "subagent_read_cache"


@dataclass
class SubagentToolTrace:
    tool_name: str
    params: Dict[str, Any]
    success: bool
    observation: str
    error: Optional[str] = None
    latency_ms: float = 0.0
    cached: bool = False


@dataclass
class SubagentResult:
    content: str
    success: bool
    profile: str
    agent_type: str
    request_id: str
    latency_ms: float = 0.0
    error: Optional[str] = None
    steps_used: int = 0
    tool_traces: List[SubagentToolTrace] = field(default_factory=list)
    # ── R-DL02: 终止原因字段 ──
    termination_reason: Optional[str] = None
    interrupted: Optional[Any] = None

    @property
    def tools_called(self) -> List[str]:
        return [trace.tool_name for trace in self.tool_traces]


def _profile_agent_type(profile: str) -> AgentType:
    return SUBAGENT_PROFILE_AGENT_TYPE.get((profile or "research").lower(), AgentType.GENERAL)


def allowed_tools_for_subagent(profile: str, parent_request: Optional[Request] = None) -> set[str]:
    allowed = set(SUBAGENT_DEFAULT_ALLOWED_TOOLS)
    normalized_profile = (profile or "research").lower()
    allowed.update(SUBAGENT_PROFILE_EXTRA_TOOLS.get(normalized_profile, frozenset()))
    if parent_request is not None and getattr(parent_request, "web_search_enabled", False):
        allowed.add("web_search")
    return {name for name in allowed if is_subagent_tool_allowed(name, allowed)}


def is_subagent_tool_allowed(tool_name: str, allowed_tools: Optional[set[str]] = None) -> bool:
    name = str(tool_name or "")
    if not name:
        return False
    if name in SUBAGENT_DENIED_TOOLS:
        return False
    if name.startswith("agent_") or name.startswith("subagent_"):
        return False
    if allowed_tools is not None and name not in allowed_tools:
        return False
    return True


def _cache_key(tool_name: str, params: Dict[str, Any]) -> str:
    canonical = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"subagent_cache:{tool_name}:{digest}"


def _parent_cache(parent_request: Optional[Request]) -> Optional[Dict[str, Any]]:
    scratchpad = getattr(parent_request, "scratchpad", None) if parent_request is not None else None
    if not isinstance(scratchpad, dict):
        return None
    cache = scratchpad.get(SUBAGENT_PARENT_CACHE_KEY)
    return cache if isinstance(cache, dict) else None


def _read_parent_cache(
    parent_request: Optional[Request],
    tool_name: str,
    params: Dict[str, Any],
    context: Dict[str, Any],
) -> Optional[str]:
    if tool_name not in SUBAGENT_CACHEABLE_TOOLS:
        return None
    cache = _parent_cache(parent_request)
    if cache is None:
        return None
    entry = cache.get(_cache_key(tool_name, params))
    if not isinstance(entry, dict) or not entry.get("success", True):
        return None
    return safe_tool_result(entry.get("data"), tool_name, context)


def _store_parent_cache(
    parent_request: Optional[Request],
    tool_name: str,
    params: Dict[str, Any],
    data: Any,
    *,
    max_entries: int,
) -> None:
    if tool_name not in SUBAGENT_CACHEABLE_TOOLS:
        return
    scratchpad = getattr(parent_request, "scratchpad", None) if parent_request is not None else None
    if not isinstance(scratchpad, dict):
        return
    try:
        encoded = json.dumps(data, ensure_ascii=False, default=str)
    except Exception:
        data = str(data)
        encoded = data
    if len(encoded) > int(os.getenv("SUBAGENT_CACHE_ENTRY_MAX_CHARS", "20000")):
        return

    cache = scratchpad.get(SUBAGENT_PARENT_CACHE_KEY)
    if not isinstance(cache, dict):
        cache = {}
        scratchpad[SUBAGENT_PARENT_CACHE_KEY] = cache
    key = _cache_key(tool_name, params)
    if key in cache:
        del cache[key]
    cache[key] = {
        "tool_name": tool_name,
        "params": dict(params or {}),
        "data": data,
        "success": True,
        "created_at": time.time(),
    }
    while len(cache) > max_entries:
        oldest = next(iter(cache))
        del cache[oldest]


def _request_value(request: Optional[Request], context: Dict[str, Any], attr: str, default: Any = "") -> Any:
    if request is not None and getattr(request, attr, None) not in (None, ""):
        return getattr(request, attr)
    return context.get(attr, default)


def _build_subagent_request(
    task: str,
    *,
    parent_request: Optional[Request],
    parent_context: Optional[Dict[str, Any]],
    profile: str,
    model: Optional[str],
) -> Request:
    context = dict(parent_context or {})
    parent_request_id = _request_value(parent_request, context, "request_id", str(uuid.uuid4())[:8])
    sub_request_id = f"{parent_request_id}:sub:{uuid.uuid4().hex[:8]}"
    parent_model = getattr(parent_request, "model", None) if parent_request is not None else None

    context_parts: List[str] = []
    parent_context_text = _request_value(parent_request, context, "context", "")
    parent_message = getattr(parent_request, "message", "") if parent_request is not None else ""
    if parent_message:
        context_parts.append(f"[Parent request]\n{parent_message}")
    if parent_context_text:
        context_parts.append(f"[Parent context]\n{parent_context_text}")

    return Request(
        message=task,
        user_id=str(_request_value(parent_request, context, "user_id", "subagent")),
        conv_id=str(_request_value(parent_request, context, "conv_id", "subagent")),
        context="\n\n".join(context_parts),
        history=None,
        intent=getattr(parent_request, "intent", None) if parent_request is not None else None,
        urgency=getattr(parent_request, "urgency", None) if parent_request is not None else None,
        request_id=sub_request_id,
        answer_mode=getattr(parent_request, "answer_mode", "standard") if parent_request is not None else "standard",
        scratchpad={},
        route_trace={},
        model=model or parent_model,
        model_config=getattr(parent_request, "model_config", None) if parent_request is not None else None,
        doc_id=_request_value(parent_request, context, "doc_id", None),
        channel=str(_request_value(parent_request, context, "channel", "")),
        account_id=str(_request_value(parent_request, context, "account_id", "")),
        sender_id=str(_request_value(parent_request, context, "sender_id", "")),
        session_key=str(_request_value(parent_request, context, "session_key", "")),
        agent_id=f"subagent:{profile}:{parent_request_id}",
        gateway_entry=bool(_request_value(parent_request, context, "gateway_entry", False)),
        permission_level="readonly",
        web_search_enabled=bool(_request_value(parent_request, context, "web_search_enabled", False)),
        tenant_id=str(_request_value(parent_request, context, "tenant_id", "default")),
        run_id=str(_request_value(parent_request, context, "run_id", "")),
        parent_execution_id=str(_request_value(parent_request, context, "execution_id", "")) or None,
        run_owner=False,
    )


def _tool_context_for_subagent(req: Request, agent_type: AgentType, parent_context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    context = dict(parent_context or {})
    context.pop("_tool_context", None)
    context.update({
        "request_id": req.request_id,
        "run_id": req.run_id,
        "execution_id": req.execution_id,
        "trace_id": req.trace_id,
        "user_id": req.user_id,
        "conv_id": req.conv_id,
        "doc_id": req.doc_id,
        "channel": req.channel,
        "account_id": req.account_id,
        "sender_id": req.sender_id,
        "session_key": req.session_key,
        "agent_id": req.agent_id,
        "agent_type": agent_type.value,
        "gateway_entry": bool(req.gateway_entry),
        "permission_level": "readonly",
        "web_search_enabled": bool(req.web_search_enabled),
    })
    context["_tool_context"] = ToolContext(
        request_id=req.request_id,
        run_id=req.run_id,
        execution_id=req.execution_id,
        trace_id=req.trace_id,
        user_id=req.user_id,
        conv_id=req.conv_id,
        doc_id=req.doc_id,
        agent_id=req.agent_id,
        permission_level="readonly",
        web_search_enabled=bool(req.web_search_enabled),
        request=req,
    )
    return context


def _build_system_prompt(profile: str, allowed_tools: Sequence[str]) -> str:
    tool_list = ", ".join(sorted(allowed_tools)) or "none"
    return (
        "You are an isolated DocFlow subagent. Complete only the delegated subtask.\n"
        "Use the provided parent request/context as read-only background. Do not assume access to the parent conversation.\n"
        "You may call only these read-only tools: "
        f"{tool_list}.\n"
        "Do not call write, edit, export, task, spawn_subagent, agent_*, or subagent_* tools.\n"
        "Return a concise final answer with evidence or uncertainty when relevant."
    )


def _parse_llm_response(resp: Any) -> tuple[Optional[str], Optional[List[Dict[str, Any]]]]:
    if not getattr(resp, "content", None):
        return None, None
    block = resp.content[0]
    return getattr(block, "text", None), getattr(block, "tool_calls", None)


async def _dispatch_middleware(middleware: Any, event: Any, **kwargs: Any) -> Any:
    if middleware is None:
        return None
    return await middleware.dispatch(event, **kwargs)


def _middleware_denied(result: Any) -> Optional[str]:
    if result is False:
        return "blocked by pre_tool middleware"
    if hasattr(result, "allowed") and not getattr(result, "allowed", True):
        return str(getattr(result, "denied_reason", "") or "blocked by pre_tool middleware")
    return None


async def _call_subagent_tool(
    *,
    tool_manager: Any,
    tool_name: str,
    params: Dict[str, Any],
    context: Dict[str, Any],
    request: Request,
    parent_request: Optional[Request],
    allowed_tools: set[str],
    middleware: Any = None,
    parent_cache_enabled: bool = True,
    sync_parent_cache: bool = False,
    cache_max_entries: int = 50,
) -> tuple[str, SubagentToolTrace]:
    started = time.monotonic()

    if not is_subagent_tool_allowed(tool_name, allowed_tools):
        observation = f"[tool_call_blocked] {tool_name} is not allowed for isolated subagents"
        return observation, SubagentToolTrace(
            tool_name=tool_name,
            params=params,
            success=False,
            observation=observation,
            error="tool_not_allowed",
            latency_ms=(time.monotonic() - started) * 1000,
        )

    from agents.harness.middleware import LifecycleEvent

    middleware_result = await _dispatch_middleware(
        middleware,
        LifecycleEvent.PRE_TOOL,
        tool_name=tool_name,
        params=params,
        request=request,
        context=context,
    )
    denied_reason = _middleware_denied(middleware_result)
    if denied_reason:
        observation = f"[tool_call_blocked] {denied_reason}"
        return observation, SubagentToolTrace(
            tool_name=tool_name,
            params=params,
            success=False,
            observation=observation,
            error=denied_reason,
            latency_ms=(time.monotonic() - started) * 1000,
        )

    if parent_cache_enabled:
        cached_observation = _read_parent_cache(parent_request, tool_name, params, context)
        if cached_observation is not None:
            cached_result = {
                "success": True,
                "tool_name": tool_name,
                "cached": True,
            }
            await _dispatch_middleware(
                middleware,
                LifecycleEvent.POST_TOOL,
                tool_name=tool_name,
                params=params,
                result=cached_result,
                request=request,
                context=context,
            )
            return cached_observation, SubagentToolTrace(
                tool_name=tool_name,
                params=params,
                success=True,
                observation=cached_observation,
                latency_ms=(time.monotonic() - started) * 1000,
                cached=True,
            )

    try:
        result = await tool_manager.call(
            tool_name,
            params,
            context=context,
            request=request,
            use_cache=True,
        )
    except Exception as ex:
        observation = f"[tool_call_failed] {ex}"
        return observation, SubagentToolTrace(
            tool_name=tool_name,
            params=params,
            success=False,
            observation=observation,
            error="tool_error",
            latency_ms=(time.monotonic() - started) * 1000,
        )
    await _dispatch_middleware(
        middleware,
        LifecycleEvent.POST_TOOL,
        tool_name=tool_name,
        params=params,
        result=result,
        request=request,
        context=context,
    )

    if getattr(result, "success", False):
        if sync_parent_cache:
            _store_parent_cache(
                parent_request,
                tool_name,
                params,
                getattr(result, "data", None),
                max_entries=cache_max_entries,
            )
        observation = safe_tool_result(getattr(result, "data", None), tool_name, context)
    else:
        observation = f"[tool_call_failed] {getattr(result, 'error', 'unknown error')}"

    return observation, SubagentToolTrace(
        tool_name=tool_name,
        params=params,
        success=bool(getattr(result, "success", False)),
        observation=observation,
        error=getattr(result, "error", None),
        latency_ms=getattr(result, "latency_ms", (time.monotonic() - started) * 1000),
        cached=bool(getattr(result, "cached", False)),
    )


async def spawn_subagent(
    *,
    client: Any,
    model: str,
    tool_manager: Any,
    task: Optional[str] = None,
    description: Optional[str] = None,
    parent_request: Optional[Request] = None,
    parent_context: Optional[Dict[str, Any]] = None,
    profile: str = "research",
    max_steps: Optional[int] = None,
    timeout_s: Optional[float] = None,
    middleware: Any = None,
    parent_cache_enabled: bool = True,
    sync_parent_cache: bool = False,
    cache_max_entries: Optional[int] = None,
) -> SubagentResult:
    max_steps = int(max_steps or os.getenv("SUBAGENT_MAX_STEPS", "20"))
    timeout_s = float(timeout_s or os.getenv("SUBAGENT_TIMEOUT_SEC", "120"))
    cache_max_entries = int(cache_max_entries or os.getenv("SUBAGENT_CACHE_MAX_ENTRIES", "50"))
    normalized_profile = (profile or "research").lower()
    agent_type = _profile_agent_type(normalized_profile)
    started = time.monotonic()
    task_text = str(task if task is not None else (description or ""))
    last_content: Dict[str, str] = {"value": ""}

    if client is None or tool_manager is None:
        return SubagentResult(
            content="Subagent cannot start because client or tool manager is missing.",
            success=False,
            profile=normalized_profile,
            agent_type=agent_type.value,
            request_id="",
            error="missing_client_or_tool_manager",
        )

    async def _run() -> SubagentResult:
        sub_request = _build_subagent_request(
            task_text,
            parent_request=parent_request,
            parent_context=parent_context,
            profile=normalized_profile,
            model=model,
        )
        allowed_tools = allowed_tools_for_subagent(normalized_profile, parent_request=sub_request)
        function_defs = tool_manager.get_function_definitions(names=sorted(allowed_tools))
        if allowed_tools and not function_defs:
            return SubagentResult(
                content="Subagent cannot start because no allowed tools are available.",
                success=False,
                profile=normalized_profile,
                agent_type=agent_type.value,
                request_id=sub_request.request_id,
                latency_ms=(time.monotonic() - started) * 1000,
                error="no_allowed_tools",
            )
        system_prompt = _build_system_prompt(normalized_profile, sorted(allowed_tools))
        messages: List[Dict[str, Any]] = [
            {"role": "user", "content": f"{sub_request.context}\n\n[Subtask]\n{sub_request.message}".strip()}
        ]
        traces: List[SubagentToolTrace] = []

        for step in range(max_steps):
            try:
                resp = await client.messages.create(
                    model=model,
                    max_tokens=1024,
                    temperature=0.0,
                    system=system_prompt,
                    messages=messages,
                    tools=function_defs,
                    tool_choice="auto",
                )
            except Exception as ex:
                return SubagentResult(
                    content=f"Subagent LLM request failed: {ex}",
                    success=False,
                    profile=normalized_profile,
                    agent_type=agent_type.value,
                    request_id=sub_request.request_id,
                    latency_ms=(time.monotonic() - started) * 1000,
                    error="llm_error",
                    steps_used=step + 1,
                    tool_traces=traces,
                )
            content, tool_calls = _parse_llm_response(resp)
            if content:
                last_content["value"] = content
            if content and not tool_calls:
                return SubagentResult(
                    content=content,
                    success=True,
                    profile=normalized_profile,
                    agent_type=agent_type.value,
                    request_id=sub_request.request_id,
                    latency_ms=(time.monotonic() - started) * 1000,
                    steps_used=step + 1,
                    tool_traces=traces,
                )

            if tool_calls:
                assistant_tool_calls = []
                tool_messages = []
                for call in tool_calls:
                    call_id = call.get("id") or str(uuid.uuid4())[:8]
                    assistant_tool_calls.append({
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": call.get("name"),
                            "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                        },
                    })
                    tool_messages.append((call_id, call))

                messages.append({
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": assistant_tool_calls,
                })
                for call_id, call in tool_messages:
                    tool_name = str(call.get("name") or "")
                    params = call.get("arguments") or {}
                    if not isinstance(params, dict):
                        params = {}
                    tool_context = _tool_context_for_subagent(sub_request, agent_type, parent_context)
                    observation, trace = await _call_subagent_tool(
                        tool_manager=tool_manager,
                        tool_name=tool_name,
                        params=params,
                        context=tool_context,
                        request=sub_request,
                        parent_request=parent_request,
                        allowed_tools=allowed_tools,
                        middleware=middleware,
                        parent_cache_enabled=parent_cache_enabled,
                        sync_parent_cache=sync_parent_cache,
                        cache_max_entries=cache_max_entries,
                    )
                    traces.append(trace)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": observation,
                    })
                continue

            return SubagentResult(
                content="Subagent LLM returned an empty response.",
                success=False,
                profile=normalized_profile,
                agent_type=agent_type.value,
                request_id=sub_request.request_id,
                latency_ms=(time.monotonic() - started) * 1000,
                error="empty_response",
                steps_used=step + 1,
                tool_traces=traces,
            )

        all_tools_failed = bool(traces) and all(not trace.success for trace in traces)
        return SubagentResult(
            content=(
                "Subagent could not complete because every tool call failed."
                if all_tools_failed
                else "Subagent reached the maximum number of steps before producing a final answer."
            ),
            success=False,
            profile=normalized_profile,
            agent_type=agent_type.value,
            request_id=sub_request.request_id,
            latency_ms=(time.monotonic() - started) * 1000,
            error="all_tools_failed" if all_tools_failed else "max_steps",
            steps_used=max_steps,
            tool_traces=traces,
        )

    try:
        return await asyncio.wait_for(_run(), timeout=timeout_s)
    except asyncio.TimeoutError:
        partial = last_content.get("value")
        return SubagentResult(
            content=partial or f"Subagent timed out after {timeout_s:g}s.",
            success=False,
            profile=normalized_profile,
            agent_type=agent_type.value,
            request_id=getattr(parent_request, "request_id", "") if parent_request is not None else "",
            latency_ms=(time.monotonic() - started) * 1000,
            error="timeout",
        )
    except Exception as ex:
        logger.exception("isolated subagent failed")
        return SubagentResult(
            content=f"Subagent failed: {ex}",
            success=False,
            profile=normalized_profile,
            agent_type=agent_type.value,
            request_id=getattr(parent_request, "request_id", "") if parent_request is not None else "",
            latency_ms=(time.monotonic() - started) * 1000,
            error="subagent_error",
        )


async def spawn_subagents_parallel(
    tasks: Sequence[Any],
    *,
    client: Any,
    model: str,
    tool_manager: Any,
    parent_request: Optional[Request] = None,
    parent_context: Optional[Dict[str, Any]] = None,
    max_parallel: Optional[int] = None,
    middleware: Any = None,
    parent_cache_enabled: bool = True,
    sync_parent_cache: bool = False,
    cache_max_entries: Optional[int] = None,
) -> List[SubagentResult]:
    max_parallel = int(max_parallel or os.getenv("SUBAGENT_MAX_PARALLEL", "5"))
    semaphore = asyncio.Semaphore(max_parallel)

    async def _one(item: Any) -> SubagentResult:
        if isinstance(item, dict):
            task = str(item.get("task") or item.get("input") or "")
            profile = str(item.get("profile") or "research")
        else:
            task = str(item)
            profile = "research"
        async with semaphore:
            return await spawn_subagent(
                client=client,
                model=model,
                tool_manager=tool_manager,
                task=task,
                parent_request=parent_request,
                parent_context=parent_context,
                profile=profile,
                middleware=middleware,
                parent_cache_enabled=parent_cache_enabled,
                sync_parent_cache=sync_parent_cache,
                cache_max_entries=cache_max_entries,
            )

    return await asyncio.gather(*[_one(item) for item in tasks])
