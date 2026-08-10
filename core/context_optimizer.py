from __future__ import annotations

import copy
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from core.lightweight_text_compressor import (
    create_lightweight_compressor,
    lightweight_compress_enabled,
)

logger = logging.getLogger(__name__)


_ON_VALUES = {"1", "true", "yes", "on", "enable", "enabled"}
_OFF_VALUES = {"0", "false", "no", "off", "disable", "disabled"}


class ContextOptimizationMode(str, Enum):
    OFF = "off"
    AUDIT = "audit"
    OPTIMIZE = "optimize"
    SIMULATE = "simulate"


@dataclass
class ContextOptimizationResult:
    enabled: bool
    mode: str
    used_compressed: bool
    original_text: str
    optimized_text: str
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    saved_tokens: Optional[int] = None
    savings_ratio: Optional[float] = None
    transforms: List[str] = field(default_factory=list)
    reason: str = ""
    error: Optional[str] = None
    duration_ms: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    optimized_messages: Optional[List[Dict[str, Any]]] = None

    def trace_metadata(self) -> Dict[str, Any]:
        """Return sanitized metrics safe for traces/logs."""
        data: Dict[str, Any] = {
            "enabled": self.enabled,
            "mode": self.mode,
            "used_compressed": self.used_compressed,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "saved_tokens": self.saved_tokens,
            "savings_ratio": self.savings_ratio,
            "transforms": list(self.transforms),
            "reason": self.reason,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data


@dataclass
class ContextOptimizerConfig:
    enabled: bool = False
    mode: ContextOptimizationMode = ContextOptimizationMode.AUDIT
    min_tokens: int = 250
    timeout_ms: int = 2000
    model: str = ""
    model_limit: int = 200000
    kompress_model: str = "disabled"
    compress_system_messages: bool = False
    protect_recent: int = 4
    telemetry: str = "off"


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _ON_VALUES:
        return True
    if value in _OFF_VALUES:
        return False
    return default


def env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, str(default))).strip())
    except (TypeError, ValueError):
        return default


def headroom_enabled() -> bool:
    return env_bool("HEADROOM_ENABLED", False)


def headroom_tool_outputs_enabled() -> bool:
    return headroom_enabled() and env_bool("HEADROOM_COMPRESS_TOOL_OUTPUTS", True)


def headroom_history_enabled() -> bool:
    return headroom_enabled() and env_bool("HEADROOM_COMPRESS_HISTORY", False)


def headroom_rag_mode() -> str:
    if not headroom_enabled():
        return "off"
    return str(os.getenv("HEADROOM_COMPRESS_RAG_RESULTS", "audit")).strip().lower() or "audit"


def headroom_rag_enabled() -> bool:
    return headroom_rag_mode() not in _OFF_VALUES


def context_optimizer_config() -> ContextOptimizerConfig:
    raw_mode = str(os.getenv("HEADROOM_MODE", "audit")).strip().lower()
    if not headroom_enabled():
        mode = ContextOptimizationMode.OFF
    elif raw_mode == ContextOptimizationMode.OPTIMIZE.value:
        mode = ContextOptimizationMode.OPTIMIZE
    elif raw_mode == ContextOptimizationMode.SIMULATE.value:
        mode = ContextOptimizationMode.SIMULATE
    else:
        mode = ContextOptimizationMode.AUDIT

    model_limit = env_int("HEADROOM_MODEL_LIMIT", 200000)
    if model_limit <= 0:
        model_limit = 200000
    return ContextOptimizerConfig(
        enabled=headroom_enabled(),
        mode=mode,
        min_tokens=max(1, env_int("HEADROOM_MIN_TOKENS", 250)),
        timeout_ms=max(0, env_int("HEADROOM_TIMEOUT_MS", 2000)),
        model=str(os.getenv("HEADROOM_MODEL", "") or ""),
        model_limit=model_limit,
        kompress_model=str(os.getenv("HEADROOM_KOMPRESS_MODEL", "disabled") or "disabled"),
        compress_system_messages=env_bool("HEADROOM_COMPRESS_SYSTEM_MESSAGES", False),
        protect_recent=max(0, env_int("HEADROOM_PROTECT_RECENT", 4)),
        telemetry=str(os.getenv("HEADROOM_TELEMETRY", "off") or "off").lower(),
    )


class ContextOptimizer:
    def __init__(
        self,
        config: Optional[ContextOptimizerConfig] = None,
        *,
        compress_func: Optional[Callable[..., Any]] = None,
        config_factory: Optional[Callable[..., Any]] = None,
    ):
        self.config = config or context_optimizer_config()
        self._compress_func = compress_func
        self._config_factory = config_factory
        if self.config.enabled:
            # Headroom's beacon is opt-in, but force a safe value for DocFlow.
            os.environ["HEADROOM_TELEMETRY"] = "off"

    def optimize_text(
        self,
        text: str,
        *,
        object_type: str,
        role: str = "assistant",
        model: str = "",
        protect_recent: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ContextOptimizationResult:
        original = text or ""
        base_metadata = {"object_type": object_type, **(metadata or {})}
        skip = self._skip_reason(original, role=role)
        if skip:
            return self._result(
                original,
                original,
                used=False,
                reason=skip,
                metadata=base_metadata,
            )

        messages = [{"role": role or "assistant", "content": original}]
        result = self._compress_messages(
            messages,
            object_type=object_type,
            model=model,
            protect_recent=protect_recent,
            metadata=base_metadata,
        )
        if result.optimized_messages and result.optimized_messages:
            optimized = str(result.optimized_messages[0].get("content") or "")
        else:
            optimized = original
        return ContextOptimizationResult(
            enabled=result.enabled,
            mode=result.mode,
            used_compressed=result.used_compressed,
            original_text=original,
            optimized_text=optimized if result.used_compressed else original,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            saved_tokens=result.saved_tokens,
            savings_ratio=result.savings_ratio,
            transforms=result.transforms,
            reason=result.reason,
            error=result.error,
            duration_ms=result.duration_ms,
            metadata=result.metadata,
            optimized_messages=result.optimized_messages,
        )

    def optimize_messages(
        self,
        messages: List[Dict[str, Any]],
        *,
        object_type: str,
        model: str = "",
        protect_recent: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ContextOptimizationResult:
        text = self._messages_text(messages)
        skip = self._skip_reason(text, role="assistant")
        base_metadata = {"object_type": object_type, **(metadata or {})}
        if skip:
            return self._result(text, text, used=False, reason=skip, metadata=base_metadata)
        return self._compress_messages(
            copy.deepcopy(messages),
            object_type=object_type,
            model=model,
            protect_recent=self.config.protect_recent if protect_recent is None else protect_recent,
            metadata=base_metadata,
        )

    def _compress_messages(
        self,
        messages: List[Dict[str, Any]],
        *,
        object_type: str,
        model: str = "",
        protect_recent: int,
        metadata: Dict[str, Any],
    ) -> ContextOptimizationResult:
        original_text = self._messages_text(messages)
        started = time.monotonic()
        try:
            compress_func, config_factory = self._load_headroom()
            if compress_func is None:
                result = self._result(
                    original_text,
                    original_text,
                    used=False,
                    reason="headroom_not_installed",
                    metadata=metadata,
                    duration_ms=self._elapsed_ms(started),
                )
                result = self._maybe_lightweight_fallback(messages, result, object_type)
                return result

            cfg = None
            if config_factory is not None:
                cfg = config_factory(
                    compress_user_messages=False,
                    compress_system_messages=self.config.compress_system_messages,
                    protect_recent=max(0, int(protect_recent)),
                    min_tokens_to_compress=self.config.min_tokens,
                    kompress_model=self.config.kompress_model,
                )

            def call() -> Any:
                kwargs: Dict[str, Any] = {
                    "model": model or self.config.model or "gpt-4o",
                    "model_limit": self.config.model_limit,
                    "optimize": True,
                }
                if cfg is not None:
                    kwargs["config"] = cfg
                else:
                    kwargs.update(
                        compress_user_messages=False,
                        compress_system_messages=self.config.compress_system_messages,
                        protect_recent=max(0, int(protect_recent)),
                        min_tokens_to_compress=self.config.min_tokens,
                        kompress_model=self.config.kompress_model,
                    )
                return compress_func(copy.deepcopy(messages), **kwargs)

            raw_result = self._run_with_timeout(call)
            result = self._from_headroom_result(
                raw_result,
                original_messages=messages,
                original_text=original_text,
                object_type=object_type,
                metadata=metadata,
                duration_ms=self._elapsed_ms(started),
            )
            # Lightweight text compression fallback: runs when Headroom
            # returned noop (e.g. plain text not recognized by SmartCrusher).
            result = self._maybe_lightweight_fallback(messages, result, object_type)
            return result
        except FutureTimeoutError:
            result = self._result(
                original_text,
                original_text,
                used=False,
                reason="timeout",
                error="timeout",
                metadata=metadata,
                duration_ms=self._elapsed_ms(started),
            )
            result = self._maybe_lightweight_fallback(messages, result, object_type)
            return result
        except Exception as ex:
            logger.warning("context_optimizer.failed object_type=%s reason=%s", object_type, ex)
            result = self._result(
                original_text,
                original_text,
                used=False,
                reason="error",
                error=type(ex).__name__,
                metadata=metadata,
                duration_ms=self._elapsed_ms(started),
            )
            result = self._maybe_lightweight_fallback(messages, result, object_type)
            return result

    def _load_headroom(self) -> tuple[Optional[Callable[..., Any]], Optional[Callable[..., Any]]]:
        if not self.config.enabled or self.config.mode == ContextOptimizationMode.OFF:
            return None, None
        if self._compress_func is not None:
            return self._compress_func, self._config_factory
        try:
            from headroom import CompressConfig, compress  # type: ignore

            return compress, CompressConfig
        except Exception:
            return None, None

    def _run_with_timeout(self, fn: Callable[[], Any]) -> Any:
        if self.config.timeout_ms <= 0:
            return fn()
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(fn)
        try:
            result = future.result(timeout=self.config.timeout_ms / 1000)
            executor.shutdown(wait=True)
            return result
        except FutureTimeoutError:
            future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        except Exception:
            executor.shutdown(wait=True)
            raise

    def _from_headroom_result(
        self,
        raw_result: Any,
        *,
        original_messages: List[Dict[str, Any]],
        original_text: str,
        object_type: str,
        metadata: Dict[str, Any],
        duration_ms: int,
    ) -> ContextOptimizationResult:
        optimized_messages = self._result_messages(raw_result)
        tokens_before = self._result_int(raw_result, "tokens_before", self._estimate_tokens(original_text))
        tokens_after = self._result_int(raw_result, "tokens_after", self._estimate_tokens(self._messages_text(optimized_messages)))
        tokens_saved = self._result_int(raw_result, "tokens_saved", max(0, tokens_before - tokens_after))
        ratio = self._result_float(
            raw_result,
            "compression_ratio",
            (tokens_saved / tokens_before) if tokens_before else 0.0,
        )
        transforms = self._result_list(raw_result, "transforms_applied")

        compatible = self._schema_compatible(original_messages, optimized_messages)
        if not compatible:
            return self._result(
                original_text,
                original_text,
                used=False,
                reason="schema_changed",
                metadata=metadata,
                input_tokens=tokens_before,
                output_tokens=tokens_before,
                saved_tokens=0,
                savings_ratio=0.0,
                transforms=transforms,
                duration_ms=duration_ms,
            )

        mode = self.config.mode.value
        can_use = self.config.mode == ContextOptimizationMode.OPTIMIZE and tokens_after < tokens_before
        reason = "optimized" if can_use else self.config.mode.value
        if tokens_after >= tokens_before:
            reason = "no_savings"
        if self.config.mode == ContextOptimizationMode.AUDIT:
            reason = "audit"
        if self.config.mode == ContextOptimizationMode.SIMULATE:
            reason = "simulate"
        return ContextOptimizationResult(
            enabled=True,
            mode=mode,
            used_compressed=can_use,
            original_text=original_text,
            optimized_text=self._messages_text(optimized_messages) if can_use else original_text,
            input_tokens=tokens_before,
            output_tokens=tokens_after,
            saved_tokens=tokens_saved,
            savings_ratio=ratio,
            transforms=transforms,
            reason=reason,
            duration_ms=duration_ms,
            metadata=metadata,
            optimized_messages=optimized_messages if can_use else None,
        )

    def _skip_reason(self, text: str, *, role: str) -> str:
        if not self.config.enabled or self.config.mode == ContextOptimizationMode.OFF:
            return "disabled"
        if role in {"system", "developer"} and not self.config.compress_system_messages:
            return "protected_role"
        estimated = self._estimate_tokens(text)
        if estimated < self.config.min_tokens:
            return "below_min_tokens"
        return ""

    def _maybe_lightweight_fallback(
        self,
        messages: List[Dict[str, Any]],
        result: ContextOptimizationResult,
        object_type: str,
    ) -> ContextOptimizationResult:
        """Apply lightweight text compression as fallback when Headroom noops."""
        if not lightweight_compress_enabled():
            return result
        if result.used_compressed:
            return result  # Headroom already compressed, don't double-compress

        lw = create_lightweight_compressor()
        any_compressed = False
        for msg in messages:
            role = str(msg.get("role") or "")
            if role in ("system", "developer"):
                continue
            content = str(msg.get("content") or "")
            if not content:
                continue
            lw_result = lw.compress(content)
            if lw_result.strategies_applied:
                msg["content"] = lw_result.text
                any_compressed = True
                for s in lw_result.strategies_applied:
                    result.transforms.append(f"lw:{s}")

        if any_compressed:
            new_text = self._messages_text(messages)
            new_tokens = self._estimate_tokens(new_text)
            old_tokens = result.output_tokens or result.input_tokens or self._estimate_tokens(result.original_text)
            saved = max(0, old_tokens - new_tokens)
            result.saved_tokens = (result.saved_tokens or 0) + saved
            result.output_tokens = new_tokens
            if result.input_tokens and result.input_tokens > 0:
                result.savings_ratio = (result.saved_tokens or 0) / result.input_tokens
            # If the mode allows optimize and we saved tokens, mark as compressed
            if self.config.mode == ContextOptimizationMode.OPTIMIZE and saved > 0:
                result.used_compressed = True
                result.optimized_text = new_text
                result.reason = "lightweight_optimized"
        return result

    def _result(
        self,
        original: str,
        optimized: str,
        *,
        used: bool,
        reason: str,
        metadata: Dict[str, Any],
        error: Optional[str] = None,
        input_tokens: Optional[int] = None,
        output_tokens: Optional[int] = None,
        saved_tokens: Optional[int] = None,
        savings_ratio: Optional[float] = None,
        transforms: Optional[List[str]] = None,
        duration_ms: int = 0,
    ) -> ContextOptimizationResult:
        in_tokens = input_tokens if input_tokens is not None else self._estimate_tokens(original)
        out_tokens = output_tokens if output_tokens is not None else self._estimate_tokens(optimized)
        saved = saved_tokens if saved_tokens is not None else max(0, in_tokens - out_tokens)
        ratio = savings_ratio if savings_ratio is not None else ((saved / in_tokens) if in_tokens else 0.0)
        return ContextOptimizationResult(
            enabled=self.config.enabled,
            mode=self.config.mode.value,
            used_compressed=used,
            original_text=original,
            optimized_text=optimized if used else original,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            saved_tokens=saved,
            savings_ratio=ratio,
            transforms=list(transforms or []),
            reason=reason,
            error=error,
            duration_ms=duration_ms,
            metadata=metadata,
        )

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len(text or "") // 4)

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    @staticmethod
    def _messages_text(messages: Optional[List[Dict[str, Any]]]) -> str:
        if not messages:
            return ""
        return "\n".join(str(msg.get("content") or "") for msg in messages)

    @staticmethod
    def _result_messages(raw_result: Any) -> List[Dict[str, Any]]:
        if isinstance(raw_result, dict):
            messages = raw_result.get("messages")
        else:
            messages = getattr(raw_result, "messages", None)
        if isinstance(messages, list):
            return [dict(msg) for msg in messages if isinstance(msg, dict)]
        return []

    @staticmethod
    def _result_int(raw_result: Any, field: str, default: int) -> int:
        value = raw_result.get(field, default) if isinstance(raw_result, dict) else getattr(raw_result, field, default)
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _result_float(raw_result: Any, field: str, default: float) -> float:
        value = raw_result.get(field, default) if isinstance(raw_result, dict) else getattr(raw_result, field, default)
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _result_list(raw_result: Any, field: str) -> List[str]:
        value = raw_result.get(field, []) if isinstance(raw_result, dict) else getattr(raw_result, field, [])
        if isinstance(value, list):
            return [str(item) for item in value]
        return []

    @staticmethod
    def _schema_compatible(original: List[Dict[str, Any]], optimized: List[Dict[str, Any]]) -> bool:
        if len(original) != len(optimized):
            return False
        for before, after in zip(original, optimized):
            if before.get("role") != after.get("role"):
                return False
            for key in ("tool_call_id", "name"):
                if before.get(key) != after.get(key):
                    return False
            if before.get("tool_calls") != after.get("tool_calls"):
                return False
        return True

