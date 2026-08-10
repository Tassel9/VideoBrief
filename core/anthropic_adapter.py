"""Anthropic Messages API 适配器（R-ANT-03 / R-PC04）

将 Anthropic 原生协议（POST /v1/messages, x-api-key 鉴权）包装为
OpenAI 兼容的调用接口，对外暴露与 AsyncLLMMessages 一致的
create() / create_stream() 签名。

协议差异处理：
- 端点路径：/v1/messages（vs OpenAI /chat/completions）
- 鉴权：x-api-key + anthropic-version（vs Bearer token）
- system prompt：顶层字段（vs messages 数组内 role=system）
- 响应结构：content[0].text（vs choices[0].message.content）
- 流式事件：content_block_start/delta（vs choices[0].delta）
- tools 格式：Anthropic {name, description, input_schema}（vs OpenAI {type, function}）
- tool_choice 格式：Anthropic {type: auto|any|tool}（vs OpenAI auto|none|{type:function}）
"""

from __future__ import annotations

import json as _json
import logging
import random
import asyncio
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import httpx

from core.llm_client import LLMResponse, LLMTextBlock, _normalize_usage
from core.prompt_cache import anthropic_cache_control_from_env

logger = logging.getLogger(__name__)

# Anthropic Messages API 要求携带版本头
_ANTHROPIC_VERSION = "2023-06-01"


class AnthropicMessagesAdapter:
    """Anthropic Messages API → OpenAI 兼容格式适配器。

    封装 Anthropic 原生协议差异，对外暴露与 AsyncLLMMessages
    完全一致的 create() / create_stream() 签名。
    """

    _RETRYABLE_STATUS: frozenset = frozenset({429, 502, 503, 504, 529})
    _RETRYABLE_EXCEPTIONS = (
        httpx.TimeoutException,
        httpx.ConnectError,
        httpx.RemoteProtocolError,
    )

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_s: float = 120.0,
    ):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s

    # ── URL 构建 ─────────────────────────────────────────────────────

    def _messages_url(self) -> str:
        """Anthropic Messages API 端点 URL。"""
        if self._base_url.endswith("/v1/messages"):
            return self._base_url
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/messages"
        return f"{self._base_url}/v1/messages"

    # ── 消息格式转换 ─────────────────────────────────────────────────

    @staticmethod
    def _to_anthropic_messages(
        messages: List[Dict[str, Any]],
        system: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """将 OpenAI 格式消息转为 Anthropic 格式，并提取 system prompt。

        OpenAI:
            messages = [{"role": "system", "content": "..."},
                        {"role": "user", "content": "..."}]

        Anthropic:
            system = "..."   (顶层字段)
            messages = [{"role": "user", "content": "..."}]
        """
        resolved_system = system
        anthropic_msgs: List[Dict[str, Any]] = []

        for m in messages:
            role = str(m.get("role", "user"))
            content = m.get("content", "")

            if role == "system":
                system_text = content if isinstance(content, str) else str(content)
                if resolved_system is None:
                    resolved_system = system_text
                elif system_text:
                    resolved_system = f"{resolved_system}\n\n{system_text}"
                continue

            # Anthropic 支持的 role: user | assistant
            if role not in ("user", "assistant"):
                role = "user"

            entry: Dict[str, Any] = {"role": role}

            # 处理 content（可能是字符串或数组）
            if isinstance(content, str):
                entry["content"] = content
            elif isinstance(content, list):
                entry["content"] = content
            else:
                entry["content"] = str(content)

            anthropic_msgs.append(entry)

        return anthropic_msgs, resolved_system

    # ── 工具格式转换（OpenAI → Anthropic）────────────────────────────

    @staticmethod
    def _convert_tools_to_anthropic(tools: list | None) -> list[dict] | None:
        """将 OpenAI 格式的工具定义转为 Anthropic 原生格式。

        OpenAI:
            [{"type": "function", "function": {"name": "...", "description": "...", "parameters": {...}}}]
        Anthropic:
            [{"name": "...", "description": "...", "input_schema": {...}}]
        """
        if not tools:
            return None
        converted: list[dict] = []
        for t in tools:
            if isinstance(t, dict):
                # OpenAI 格式
                if t.get("type") == "function" and "function" in t:
                    func = t["function"]
                    converted.append({
                        "name": str(func.get("name", "")),
                        "description": str(func.get("description", "")),
                        "input_schema": func.get("parameters", {"type": "object", "properties": {}}),
                    })
                # 已是 Anthropic 格式（直接透传）
                elif "name" in t and "input_schema" in t:
                    converted.append(t)
                else:
                    logger.warning("Unknown tool format, skipping: %s", str(t)[:120])
        return converted or None

    @staticmethod
    def _convert_tool_choice_to_anthropic(tool_choice: Any) -> dict | None:
        """将 OpenAI 格式的 tool_choice 转为 Anthropic 原生格式。

        OpenAI → Anthropic:
            "auto" / None              → {"type": "auto"}
            "none"                     → None (不传 tool_choice，behavior 等价)
            "required"                 → {"type": "any"}
            {"type": "function", ...}  → {"type": "tool", "name": "..."}
        """
        if tool_choice is None:
            return {"type": "auto"}

        if isinstance(tool_choice, str):
            tc = tool_choice.strip().lower()
            if tc in ("", "auto"):
                return {"type": "auto"}
            if tc in ("none", "off"):
                return None
            if tc == "required":
                return {"type": "any"}
            # 按工具名强制选择
            return {"type": "tool", "name": tc}

        if isinstance(tool_choice, dict):
            tc_type = str(tool_choice.get("type", "")).lower()
            if tc_type == "function":
                func = tool_choice.get("function", {})
                name = str(func.get("name", ""))
                if name:
                    return {"type": "tool", "name": name}
            if tc_type == "auto":
                return {"type": "auto"}
            if tc_type == "any":
                return {"type": "any"}
            if tc_type == "tool":
                name = str(tool_choice.get("name", ""))
                if name:
                    return {"type": "tool", "name": name}

        logger.warning("Unrecognised tool_choice format: %s", tool_choice)
        return None

    # ── 响应格式转换 ─────────────────────────────────────────────────

    @staticmethod
    def _to_llm_response(data: Dict[str, Any]) -> LLMResponse:
        """将 Anthropic 响应转为 OpenAI 兼容的 LLMResponse。

        Anthropic response:
            {"id": "...", "type": "message", "role": "assistant",
             "content": [{"type": "text", "text": "..."}],
             "model": "...", "stop_reason": "end_turn",
             "usage": {"input_tokens": 10, "output_tokens": 20}}

        → OpenAI 兼容:
            {"choices": [{"message": {"content": "..."}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 20}}
        """
        content_blocks: List[LLMTextBlock] = []
        text_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []

        for block in data.get("content") or []:
            block_type = block.get("type", "")
            if block_type == "text":
                text_parts.append(str(block.get("text", "")))
            elif block_type == "tool_use":
                tool_calls.append({
                    "id": block.get("id", ""),
                    "name": block.get("name", ""),
                    "arguments": block.get("input", {}),
                })

        combined_text = "\n".join(text_parts) if text_parts else None

        # 构建 LLMTextBlock
        block = LLMTextBlock(
            text=combined_text,
            tool_calls=tool_calls if tool_calls else None,
        )
        content_blocks.append(block)

        # finish_reason 映射
        stop_reason = data.get("stop_reason", "")
        finish_reason_map = {
            "end_turn": "stop",
            "max_tokens": "length",
            "stop_sequence": "stop",
            "tool_use": "tool_calls",
        }
        finish_reason = finish_reason_map.get(stop_reason, stop_reason or None)

        usage = _normalize_usage(data.get("usage") or {})

        return LLMResponse(content=content_blocks, raw=data, usage=usage, finish_reason=finish_reason)

    # ── 同步调用 ─────────────────────────────────────────────────────

    async def create(
        self,
        *,
        model: str,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: int = 3,
        **extra: Any,
    ) -> LLMResponse:
        """同步调用 Anthropic Messages API，返回 LLMResponse。"""
        anthropic_msgs, resolved_system = self._to_anthropic_messages(messages, system)

        if not anthropic_msgs:
            raise ValueError("Anthropic API 需要至少一条 user/assistant 消息")

        payload: Dict[str, Any] = {
            "model": model,
            "messages": anthropic_msgs,
            "max_tokens": max_tokens or 4096,
            "stream": False,
        }
        if resolved_system:
            payload["system"] = resolved_system
        if temperature is not None:
            payload["temperature"] = temperature
        cache_control = anthropic_cache_control_from_env()
        if cache_control:
            payload["cache_control"] = cache_control

        # R-PC04: 透传 tools / tool_choice → Anthropic 原生格式
        openai_tools = extra.get("tools")
        anthropic_tools = AnthropicMessagesAdapter._convert_tools_to_anthropic(openai_tools)
        if anthropic_tools:
            payload["tools"] = anthropic_tools
            tool_choice = AnthropicMessagesAdapter._convert_tool_choice_to_anthropic(
                extra.get("tool_choice")
            )
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        last_error: Optional[Exception] = None

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for attempt in range(max_retries + 1):
                try:
                    response = await client.post(
                        self._messages_url(),
                        headers={
                            "x-api-key": self._api_key,
                            "anthropic-version": _ANTHROPIC_VERSION,
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )

                    if response.status_code in self._RETRYABLE_STATUS:
                        last_error = RuntimeError(
                            f"Anthropic retryable error: HTTP {response.status_code}"
                        )
                        if attempt < max_retries:
                            wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                            logger.warning(
                                "Anthropic HTTP %s，第 %s/%s 次重试，等待 %.1fs",
                                response.status_code, attempt + 1, max_retries, wait,
                            )
                            await asyncio.sleep(wait)
                            continue
                        raise last_error

                    if response.is_error:
                        body = await response.aread()
                        body_text = body.decode("utf-8", errors="ignore")
                        raise RuntimeError(
                            f"Anthropic request failed: HTTP {response.status_code} - {body_text[:500]}"
                        )

                    data = response.json()
                    return self._to_llm_response(data)

                except self._RETRYABLE_EXCEPTIONS as ex:
                    last_error = ex
                    if attempt < max_retries:
                        wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                        logger.warning(
                            "Anthropic 网络异常: %s，第 %s/%s 次重试，等待 %.1fs",
                            ex, attempt + 1, max_retries, wait,
                        )
                        await asyncio.sleep(wait)
                        continue
                    raise

        if last_error:
            raise last_error
        raise RuntimeError("Anthropic request failed after all retries")

    # ── 流式调用 ─────────────────────────────────────────────────────

    async def create_stream(
        self,
        *,
        model: str,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: int = 3,
        **extra: Any,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """流式调用 Anthropic Messages API，输出 OpenAI 兼容的 SSE 事件。

        事件格式（与 AsyncLLMMessages.create_stream 一致）：
            {"type": "content", "delta": "文本增量", "finish_reason": None, "usage": None}
            {"type": "done", "delta": "", "finish_reason": "stop", "usage": {...}}
        """
        anthropic_msgs, resolved_system = self._to_anthropic_messages(messages, system)

        if not anthropic_msgs:
            raise ValueError("Anthropic 流式 API 需要至少一条 user/assistant 消息")

        payload: Dict[str, Any] = {
            "model": model,
            "messages": anthropic_msgs,
            "max_tokens": max_tokens or 4096,
            "stream": True,
        }
        if resolved_system:
            payload["system"] = resolved_system
        if temperature is not None:
            payload["temperature"] = temperature
        cache_control = anthropic_cache_control_from_env()
        if cache_control:
            payload["cache_control"] = cache_control

        # R-PC04: 透传 tools / tool_choice → Anthropic 原生格式
        openai_tools = extra.get("tools")
        anthropic_tools = AnthropicMessagesAdapter._convert_tools_to_anthropic(openai_tools)
        if anthropic_tools:
            payload["tools"] = anthropic_tools
            tool_choice = AnthropicMessagesAdapter._convert_tool_choice_to_anthropic(
                extra.get("tool_choice")
            )
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        last_error: Optional[Exception] = None

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for attempt in range(max_retries + 1):
                emitted = False
                finish_reason: Optional[str] = None
                usage: Optional[Dict[str, int]] = None
                accumulated_text: str = ""

                try:
                    async with client.stream(
                        "POST",
                        self._messages_url(),
                        headers={
                            "x-api-key": self._api_key,
                            "anthropic-version": _ANTHROPIC_VERSION,
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    ) as response:
                        if response.status_code in self._RETRYABLE_STATUS:
                            last_error = RuntimeError(
                                f"Anthropic stream retryable: HTTP {response.status_code}"
                            )
                            if attempt < max_retries:
                                wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                                logger.warning(
                                    "Anthropic 流式 HTTP %s，第 %s/%s 次重试，等待 %.1fs",
                                    response.status_code, attempt + 1, max_retries, wait,
                                )
                                await asyncio.sleep(wait)
                                continue
                            raise last_error

                        if response.is_error:
                            body = await response.aread()
                            body_text = body.decode("utf-8", errors="ignore")
                            raise RuntimeError(
                                f"Anthropic stream failed: HTTP {response.status_code} - {body_text[:500]}"
                            )

                        async for line in response.aiter_lines():
                            if not line:
                                continue
                            line = line.strip()
                            if not line or line.startswith(":"):
                                continue
                            if not line.startswith("data:"):
                                continue

                            data_text = line[5:].strip()
                            if not data_text:
                                continue

                            try:
                                event = _json.loads(data_text)
                            except _json.JSONDecodeError:
                                continue

                            event_type = event.get("type", "")

                            if event_type == "message_start":
                                raw_usage = (event.get("message") or {}).get("usage") or event.get("usage") or {}
                                if raw_usage:
                                    usage = _normalize_usage(raw_usage)

                            # ── content_block_delta: 文本增量 ──
                            if event_type == "content_block_delta":
                                delta = event.get("delta") or {}
                                if delta.get("type") == "text_delta":
                                    text_delta = str(delta.get("text", ""))
                                    if text_delta:
                                        emitted = True
                                        accumulated_text += text_delta
                                        yield {
                                            "type": "content",
                                            "delta": text_delta,
                                            "finish_reason": finish_reason,
                                            "usage": usage,
                                        }

                            # ── message_delta: stop_reason + usage ──
                            elif event_type == "message_delta":
                                delta = event.get("delta") or {}
                                raw_stop = delta.get("stop_reason", "")
                                finish_reason_map = {
                                    "end_turn": "stop",
                                    "max_tokens": "length",
                                    "stop_sequence": "stop",
                                    "tool_use": "tool_calls",
                                }
                                finish_reason = finish_reason_map.get(raw_stop, raw_stop or None)

                                raw_usage = event.get("usage") or {}
                                if raw_usage:
                                    usage = _normalize_usage(raw_usage)

                            # ── error 事件 ──
                            elif event_type == "error":
                                error_msg = event.get("error", {}).get("message", str(event))
                                raise RuntimeError(f"Anthropic stream error: {error_msg}")

                        # ── 发送完成事件 ──
                        yield {
                            "type": "done",
                            "delta": "",
                            "finish_reason": finish_reason,
                            "usage": usage,
                        }
                        return

                except self._RETRYABLE_EXCEPTIONS as ex:
                    if emitted:
                        raise
                    last_error = ex
                    if attempt < max_retries:
                        wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                        logger.warning(
                            "Anthropic 流式网络异常: %s，第 %s/%s 次重试，等待 %.1fs",
                            ex, attempt + 1, max_retries, wait,
                        )
                        await asyncio.sleep(wait)
                        continue
                    raise
                except _json.JSONDecodeError as ex:
                    raise RuntimeError(f"Anthropic stream parse failed: {ex}") from ex

        if last_error:
            raise last_error
        raise RuntimeError("Anthropic stream request failed after all retries")
