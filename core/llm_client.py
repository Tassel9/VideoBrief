from __future__ import annotations

import asyncio
import json as _json
import logging
import os
import random
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core.prompt_cache import apply_openai_prompt_cache_params, normalize_usage

logger = logging.getLogger(__name__)

# Lazy import to avoid circular deps at module level
_tenant_runtime = None


def _get_tenant_runtime():
    global _tenant_runtime
    if _tenant_runtime is None:
        from core.tenant_runtime import get_tenant_runtime as _gtr
        _tenant_runtime = _gtr()
    return _tenant_runtime


def _normalize_usage(usage_raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, int]]:
    return normalize_usage(usage_raw)


@dataclass
class LLMTextBlock:
    text: Optional[str] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None  # Phase 1: function calling 响应
    reasoning: Optional[str] = None


@dataclass
class LLMResponse:
    content: List[LLMTextBlock]
    raw: Dict[str, Any]
    usage: Optional[Dict[str, int]] = None  # Phase 1: token 用量追踪
    finish_reason: Optional[str] = None  # "stop" | "length" | "tool_calls" | None

    @classmethod
    def from_raw(cls, data: Dict[str, Any]) -> "LLMResponse":
        """从 DeepSeek/OpenAI API 原始响应构建 LLMResponse。

        解析策略：直接在 raw JSON 上提取，不依赖 SDK 对象模型。
        兼容 DeepSeek 和 OpenAI 的细微格式差异。
        """
        choices = data.get("choices") or []
        content_blocks: List[LLMTextBlock] = []

        if choices:
            message = (choices[0] or {}).get("message") or {}
            text = message.get("content")
            reasoning = message.get("reasoning_content")
            tool_calls_raw = message.get("tool_calls")

            # 构建 LLMTextBlock
            parsed_tool_calls = None
            if tool_calls_raw:
                parsed_tool_calls = []
                for tc in tool_calls_raw:
                    func = tc.get("function") or {}
                    arguments = func.get("arguments", "{}")
                    if isinstance(arguments, str):
                        try:
                            arguments = _json.loads(arguments)
                        except (_json.JSONDecodeError, TypeError):
                            arguments = {}
                    parsed_tool_calls.append({
                        "id": tc.get("id"),
                        "name": func.get("name"),
                        "arguments": arguments,
                    })

            block = LLMTextBlock(
                text=text if isinstance(text, str) else None,
                tool_calls=parsed_tool_calls,
                reasoning=reasoning if isinstance(reasoning, str) else None,
            )
            content_blocks.append(block)

        # 提取 usage
        usage = _normalize_usage(data.get("usage"))

        # 提取 finish_reason
        finish_reason = None
        if choices:
            finish_reason = (choices[0] or {}).get("finish_reason")

        return cls(content=content_blocks, raw=data, usage=usage, finish_reason=finish_reason)


class AsyncLLMMessages:
    """LLM API 消息发送器，内置自动重试和指数退避。

    R-EH01：429/5xx/网络错误时自动重试（默认 3 次），不可重试错误（401/403/400）直接抛出。
    R-ANT-04：支持 api_type="anthropic" 时自动路由到 AnthropicMessagesAdapter。
    """

    _RETRYABLE_STATUS: frozenset = frozenset({429, 502, 503, 504})
    _RETRYABLE_EXCEPTIONS = (httpx.TimeoutException, httpx.ConnectError,
                              httpx.RemoteProtocolError)

    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 60.0, default_params: Optional[Dict[str, Any]] = None, provider_router: Any = None, api_type: str = "openai"):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._default_params = default_params or {}
        self._provider_router = provider_router
        self._api_type = api_type

        # R-ANT-04: Anthropic 协议适配器（惰性初始化）
        self._anthropic_adapter: Any = None
        if api_type == "anthropic":
            from core.anthropic_adapter import AnthropicMessagesAdapter
            self._anthropic_adapter = AnthropicMessagesAdapter(
                api_key=api_key, base_url=base_url, timeout_s=timeout_s,
            )

    async def create(
        self,
        *,
        model: str,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: int = 3,
        tenant_id: Optional[str] = None,
        **extra: Any,
    ) -> LLMResponse:
        # ── Phase 2: Tenant concurrency & rate limiting ──
        runtime = _get_tenant_runtime()
        tid = tenant_id or "default"
        slot_held = False
        try:
            await runtime.check_rpm(tid)
            await runtime.check_tpm(tid, max_tokens or 0)
            await runtime.llm_slot(tid)
            slot_held = True
        except Exception:
            if os.getenv("DOCFLOW_TENANT_RUNTIME_FAIL_OPEN", "0").lower() not in {"1", "true", "yes", "on"}:
                raise
            logger.warning("Tenant slot/RPM/TPM check failed open for tenant=%s", tid, exc_info=True)

        try:
            return await self._create_impl(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                max_retries=max_retries,
                **extra,
            )
        finally:
            if slot_held:
                try:
                    runtime.llm_slot_release(tid)
                except Exception:
                    pass

    async def _create_impl(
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
        # ── Phase 1: 透传 function calling 参数 (tools / tool_choice / thinking)
        for key in ("tools", "tool_choice", "thinking"):
            if key not in extra and key in self._default_params:
                extra[key] = self._default_params[key]

        # R-EH02: 多 Provider 故障切换（DEAD-001 修复）
        if self._provider_router is not None:
            return await self._provider_router.create(
                model=model,
                messages=list(messages),
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                max_retries=max_retries,
                **extra,
            )

        # R-ANT-04: Anthropic 协议适配器路由
        if self._anthropic_adapter is not None:
            return await self._anthropic_adapter.create(
                model=model,
                messages=list(messages),
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                max_retries=max_retries,
                **extra,
            )

        chat_messages = self._normalize_messages(messages, system=system)
        payload: Dict[str, Any] = {
            "model": model,
            "messages": chat_messages,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        for key in ("tools", "tool_choice", "thinking"):
            if key in extra:
                payload[key] = extra[key]

        # 保留 extra_body 兼容
        if "extra_body" in extra:
            payload.update(extra["extra_body"])
        elif "extra_body" in self._default_params:
            payload.update(self._default_params["extra_body"])

        apply_openai_prompt_cache_params(
            payload,
            model=model,
            base_url=self._base_url,
            extra=extra,
            default_params=self._default_params,
        )

        last_error: Optional[Exception] = None

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for attempt in range(max_retries + 1):
                try:
                    response = await client.post(
                        self._chat_completions_url(),
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )

                    # ── 可重试状态码 ──────────────────────────────
                    if response.status_code in self._RETRYABLE_STATUS:
                        last_error = RuntimeError(
                            f"LLM retryable error: HTTP {response.status_code} - {response.text[:200]}"
                        )
                        if attempt < max_retries:
                            wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                            logger.warning(
                                "LLM 调用 HTTP %s，第 %s/%s 次重试，等待 %.1fs",
                                response.status_code, attempt + 1, max_retries, wait,
                            )
                            await asyncio.sleep(wait)
                            continue
                        raise last_error

                    # ── 不可重试状态码 ────────────────────────────
                    if response.is_error:
                        raise RuntimeError(
                            f"LLM request failed: HTTP {response.status_code} - {response.text[:500]}"
                        )

                    data = response.json()
                    return LLMResponse.from_raw(data)

                except self._RETRYABLE_EXCEPTIONS as ex:
                    last_error = ex
                    if attempt < max_retries:
                        wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                        logger.warning(
                            "LLM 网络异常: %s，第 %s/%s 次重试，等待 %.1fs",
                            ex, attempt + 1, max_retries, wait,
                        )
                        await asyncio.sleep(wait)
                        continue
                    raise

        # unreachable but safe
        if last_error:
            raise last_error
        raise RuntimeError("LLM request failed after all retries")

    async def create_stream(
        self,
        *,
        model: str,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        stream_options: Optional[Dict[str, Any]] = None,
        max_retries: int = 3,
        tenant_id: Optional[str] = None,
        **extra: Any,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        # ── Phase 2: Tenant concurrency slot held for entire stream ──
        runtime = _get_tenant_runtime()
        tid = tenant_id or "default"
        slot_held = False
        try:
            await runtime.check_rpm(tid)
            await runtime.check_tpm(tid, max_tokens or 0)
            await runtime.llm_slot(tid)
            slot_held = True
        except Exception:
            if os.getenv("DOCFLOW_TENANT_RUNTIME_FAIL_OPEN", "0").lower() not in {"1", "true", "yes", "on"}:
                raise
            logger.warning("Tenant slot/RPM/TPM stream check failed open for tenant=%s", tid, exc_info=True)
        # ── Phase 4: Apply tenant model parameters if caller didn't specify ──
        try:
            cfg = runtime.get(tid)
            if temperature is None and cfg.temperature is not None:
                temperature = cfg.temperature
            if max_tokens is None and cfg.max_tokens is not None:
                max_tokens = cfg.max_tokens
        except Exception:
            pass
        try:
            async for event in self._create_stream_impl(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                stream_options=stream_options,
                max_retries=max_retries,
                **extra,
            ):
                yield event
        finally:
            if slot_held:
                try:
                    runtime.llm_slot_release(tid)
                except Exception:
                    pass

    async def _create_stream_impl(
        self,
        *,
        model: str,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        stream_options: Optional[Dict[str, Any]] = None,
        max_retries: int = 3,
        **extra: Any,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        # R-ANT-04: Anthropic 协议适配器流式路由
        if self._anthropic_adapter is not None:
            async for event in self._anthropic_adapter.create_stream(
                model=model,
                messages=list(messages),
                max_tokens=max_tokens,
                system=system,
                temperature=temperature,
                max_retries=max_retries,
                **extra,
            ):
                yield event
            return

        chat_messages = self._normalize_messages(messages, system=system)
        payload: Dict[str, Any] = {
            "model": model,
            "messages": chat_messages,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        for key in ("tools", "tool_choice", "thinking"):
            if key in extra:
                payload[key] = extra[key]
            elif key in self._default_params:
                payload[key] = self._default_params[key]

        if "extra_body" in extra:
            payload.update(extra["extra_body"])
        elif "extra_body" in self._default_params:
            payload.update(self._default_params["extra_body"])

        apply_openai_prompt_cache_params(
            payload,
            model=model,
            base_url=self._base_url,
            extra=extra,
            default_params=self._default_params,
        )

        requested_stream_options = stream_options
        if requested_stream_options is not None:
            payload["stream_options"] = requested_stream_options
        else:
            payload["stream_options"] = {"include_usage": True}

        last_error: Optional[Exception] = None
        drop_stream_options = False

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            for attempt in range(max_retries + 2):
                emitted = False
                usage: Optional[Dict[str, int]] = None
                finish_reason: Optional[str] = None
                tool_call_deltas: Dict[int, Dict[str, Any]] = {}
                effective_payload = dict(payload)
                if drop_stream_options:
                    effective_payload.pop("stream_options", None)

                try:
                    async with client.stream(
                        "POST",
                        self._chat_completions_url(),
                        headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Content-Type": "application/json",
                        },
                        json=effective_payload,
                    ) as response:
                        if response.status_code in self._RETRYABLE_STATUS:
                            last_error = RuntimeError(
                                f"LLM stream retryable error: HTTP {response.status_code}"
                            )
                            if attempt < max_retries:
                                wait = (2 ** attempt) * (0.75 + random.random() * 0.5)
                                logger.warning(
                                    "LLM 流式调用 HTTP %s，第 %s/%s 次重试，等待 %.1fs",
                                    response.status_code,
                                    attempt + 1,
                                    max_retries,
                                    wait,
                                )
                                await asyncio.sleep(wait)
                                continue
                            raise last_error

                        if response.status_code == 400 and not drop_stream_options and "stream_options" in effective_payload:
                            body = await response.aread()
                            body_text = body.decode("utf-8", errors="ignore")
                            if requested_stream_options is None and "stream_options" in body_text:
                                drop_stream_options = True
                                last_error = RuntimeError(
                                    f"LLM stream_options rejected: HTTP 400 - {body_text[:200]}"
                                )
                                continue
                            raise RuntimeError(f"LLM stream request failed: HTTP 400 - {body_text[:500]}")

                        if response.is_error:
                            body = await response.aread()
                            body_text = body.decode("utf-8", errors="ignore")
                            raise RuntimeError(
                                f"LLM stream request failed: HTTP {response.status_code} - {body_text[:500]}"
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
                            if data_text == "[DONE]":
                                break

                            chunk = _json.loads(data_text)
                            chunk_usage = _normalize_usage(chunk.get("usage"))
                            if chunk_usage:
                                usage = chunk_usage

                            choices = chunk.get("choices") or []
                            if not choices:
                                continue

                            choice = choices[0] or {}
                            if choice.get("finish_reason") is not None:
                                finish_reason = choice.get("finish_reason")
                            delta = choice.get("delta") or {}

                            reasoning_delta = delta.get("reasoning_content")
                            if isinstance(reasoning_delta, str) and reasoning_delta:
                                emitted = True
                                yield {
                                    "type": "reasoning",
                                    "delta": reasoning_delta,
                                    "finish_reason": finish_reason,
                                    "usage": usage,
                                }

                            content_delta = delta.get("content")
                            if isinstance(content_delta, str) and content_delta:
                                emitted = True
                                yield {
                                    "type": "content",
                                    "delta": content_delta,
                                    "finish_reason": finish_reason,
                                    "usage": usage,
                                }

                            for tool_call_delta in delta.get("tool_calls") or []:
                                self._accumulate_tool_call_delta(tool_call_deltas, tool_call_delta)

                        tool_calls = self._finalize_stream_tool_calls(tool_call_deltas)
                        if tool_calls:
                            emitted = True
                            yield {
                                "type": "tool_calls",
                                "delta": "",
                                "tool_calls": tool_calls,
                                "finish_reason": finish_reason,
                                "usage": usage,
                            }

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
                            "LLM 流式网络异常: %s，第 %s/%s 次重试，等待 %.1fs",
                            ex,
                            attempt + 1,
                            max_retries,
                            wait,
                        )
                        await asyncio.sleep(wait)
                        continue
                    raise
                except _json.JSONDecodeError as ex:
                    raise RuntimeError(f"LLM stream parse failed: {ex}") from ex

        if last_error:
            raise last_error
        raise RuntimeError("LLM stream request failed after all retries")

    def _chat_completions_url(self) -> str:
        if self._base_url.endswith("/chat/completions"):
            return self._base_url
        return f"{self._base_url}/chat/completions"

    @staticmethod
    def _normalize_messages(
        messages: List[Dict[str, Any]],
        *,
        system: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """处理四种 role：system / user / assistant / tool。

        - assistant 消息可含 tool_calls
        - tool 消息含 tool_call_id
        """
        normalized: List[Dict[str, Any]] = []
        if system:
            normalized.append({"role": "system", "content": str(system)})
        for message in messages:
            role = str(message.get("role") or "user")
            if role not in {"system", "user", "assistant", "tool"}:
                role = "user"

            entry: Dict[str, Any] = {"role": role, "content": str(message.get("content") or "")}

            # Phase 1: 保留 assistant 消息的 tool_calls
            if role == "assistant" and message.get("tool_calls"):
                entry["tool_calls"] = message["tool_calls"]

            # Phase 1: 保留 tool 消息的 tool_call_id
            if role == "tool" and message.get("tool_call_id"):
                entry["tool_call_id"] = message["tool_call_id"]

            normalized.append(entry)
        return normalized

    @staticmethod
    def _accumulate_tool_call_delta(
        tool_calls: Dict[int, Dict[str, Any]],
        delta: Dict[str, Any],
    ) -> None:
        try:
            index = int(delta.get("index", len(tool_calls)))
        except (TypeError, ValueError):
            index = len(tool_calls)
        item = tool_calls.setdefault(
            index,
            {"id": None, "name": "", "arguments_raw": "", "type": "function"},
        )
        if delta.get("id"):
            item["id"] = delta.get("id")
        if delta.get("type"):
            item["type"] = delta.get("type")
        function_delta = delta.get("function") or {}
        name_delta = function_delta.get("name")
        if isinstance(name_delta, str):
            item["name"] += name_delta
        args_delta = function_delta.get("arguments")
        if isinstance(args_delta, str):
            item["arguments_raw"] += args_delta

    @staticmethod
    def _finalize_stream_tool_calls(tool_calls: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
        parsed: List[Dict[str, Any]] = []
        for index in sorted(tool_calls):
            item = tool_calls[index]
            arguments_raw = item.get("arguments_raw") or "{}"
            try:
                arguments = _json.loads(arguments_raw) if isinstance(arguments_raw, str) else {}
            except (_json.JSONDecodeError, TypeError):
                arguments = {}
            parsed.append({
                "id": item.get("id") or f"tool_call_{index}",
                "name": item.get("name") or "",
                "arguments": arguments,
            })
        return parsed

    @staticmethod
    def _extract_text(data: Dict[str, Any]) -> str:
        """向后兼容的文本提取（旧路径仍可用）。"""
        choices = data.get("choices") or []
        if not choices:
            return ""
        message = (choices[0] or {}).get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    parts.append(str(part.get("text") or part.get("content") or ""))
            return "".join(parts)
        return ""


class AsyncLLMClient:
    """OpenAI-compatible chat client used for DeepSeek-backed text generation.

    R-EH02：支持通过 provider_router 实现多 Provider 故障切换。
    R-ANT-04：支持 api_type="anthropic" 时路由到 Anthropic 适配器。
    不传 provider_router 时行为与原有单 Provider 模式完全一致。
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_s: float = 60.0,
        provider_router: Any = None,  # Optional[LLMProviderRouter]
        default_params: Optional[Dict[str, Any]] = None,
        api_type: str = "openai",
    ):
        if not api_key:
            raise ValueError("api_key is required")
        if not base_url:
            raise ValueError("base_url is required")
        self.messages = AsyncLLMMessages(
            api_key=api_key, base_url=base_url, timeout_s=timeout_s,
            default_params=default_params,
            provider_router=provider_router,
            api_type=api_type,
        )
        self._provider_router = provider_router

    @property
    def has_provider_fallback(self) -> bool:
        """是否启用了多 Provider 故障切换。"""
        return self._provider_router is not None
