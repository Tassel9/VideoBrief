"""Prompt cache usage, trace, and opt-in payload helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Mapping, MutableMapping
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_trace_write_lock = threading.Lock()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _put_if_not_none(target: dict[str, Any], key: str, value: Any) -> None:
    converted = _int_or_none(value)
    if converted is not None:
        target[key] = converted


def normalize_usage(usage_raw: Mapping[str, Any] | None) -> dict[str, int] | None:
    """Normalize provider usage without dropping prompt cache fields."""

    if not usage_raw:
        return None

    usage: dict[str, int] = {}
    prompt_tokens = _int_or_none(usage_raw.get("prompt_tokens"))
    completion_tokens = _int_or_none(usage_raw.get("completion_tokens"))
    input_tokens = _int_or_none(usage_raw.get("input_tokens"))
    output_tokens = _int_or_none(usage_raw.get("output_tokens"))

    if input_tokens is None:
        input_tokens = prompt_tokens or 0
    if output_tokens is None:
        output_tokens = completion_tokens or 0
    if prompt_tokens is None:
        prompt_tokens = input_tokens
    if completion_tokens is None:
        completion_tokens = output_tokens

    usage["input_tokens"] = input_tokens
    usage["output_tokens"] = output_tokens
    usage["prompt_tokens"] = prompt_tokens
    usage["completion_tokens"] = completion_tokens

    total_tokens = _int_or_none(usage_raw.get("total_tokens"))
    if total_tokens is None:
        total_tokens = input_tokens + output_tokens
    usage["total_tokens"] = total_tokens

    completion_details = usage_raw.get("completion_tokens_details") or {}
    if isinstance(completion_details, Mapping):
        reasoning_tokens = usage_raw.get("reasoning_tokens")
        if reasoning_tokens is None:
            reasoning_tokens = completion_details.get("reasoning_tokens")
        _put_if_not_none(
            usage,
            "reasoning_tokens",
            reasoning_tokens,
        )
    else:
        _put_if_not_none(usage, "reasoning_tokens", usage_raw.get("reasoning_tokens"))

    prompt_details = usage_raw.get("prompt_tokens_details") or {}
    cached_tokens = usage_raw.get("cached_input_tokens")
    if cached_tokens is None and isinstance(prompt_details, Mapping):
        cached_tokens = prompt_details.get("cached_tokens")
    # DeepSeek: prompt_cache_hit_tokens（OpenAI 兼容字段外的原生缓存命中 token 数）
    if cached_tokens is None:
        cached_tokens = usage_raw.get("prompt_cache_hit_tokens")
    _put_if_not_none(usage, "cached_input_tokens", cached_tokens)

    _put_if_not_none(usage, "cache_read_input_tokens", usage_raw.get("cache_read_input_tokens"))
    cache_creation_input_tokens = usage_raw.get("cache_creation_input_tokens")
    cache_creation = usage_raw.get("cache_creation") or {}
    if cache_creation_input_tokens is None and isinstance(cache_creation, Mapping):
        cache_creation_input_tokens = sum(
            _int_or_none(value) or 0
            for key, value in cache_creation.items()
            if str(key).endswith("_input_tokens")
        )
    _put_if_not_none(usage, "cache_creation_input_tokens", cache_creation_input_tokens)
    if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
        usage["total_input_tokens"] = (
            usage["input_tokens"]
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
        )

    return usage


def cache_hit_ratio(usage: Mapping[str, Any] | None) -> float | None:
    if not usage:
        return None

    cached_input = _int_or_none(usage.get("cached_input_tokens"))
    prompt_tokens = _int_or_none(usage.get("prompt_tokens"))
    if cached_input is not None and prompt_tokens and prompt_tokens > 0:
        return round(cached_input / prompt_tokens, 6)

    cache_read = _int_or_none(usage.get("cache_read_input_tokens"))
    if cache_read is not None:
        input_tokens = _int_or_none(usage.get("input_tokens")) or 0
        cache_create = _int_or_none(usage.get("cache_creation_input_tokens")) or 0
        total_input = input_tokens + cache_read + cache_create
        if total_input > 0:
            return round(cache_read / total_input, 6)

    return None


def prompt_cache_trace(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Build a raw-free prompt cache trace object from normalized usage."""

    if (
        not usage
        or not _env_bool("PROMPT_CACHE_METRICS_ENABLED", True)
        or not _env_bool("PROMPT_CACHE_TRACE_ENABLED", True)
    ):
        return None

    keys = (
        "input_tokens",
        "output_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cached_input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    )
    trace: dict[str, Any] = {}
    for key in keys:
        value = _int_or_none(usage.get(key))
        if value is not None:
            trace[key] = value

    ratio = cache_hit_ratio(usage)
    if ratio is not None:
        trace["cache_hit_ratio"] = ratio

    has_cache_metric = any(
        key in trace for key in ("cached_input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )
    if not has_cache_metric and ratio is None:
        return None
    return trace


def _safe_segment(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "none"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_prompt_cache_key(
    *,
    mode: str,
    provider: str,
    model: str,
    agent_type: str = "",
    tenant_id: str = "",
    user_id: str = "",
    conv_id: str = "",
) -> str | None:
    mode = (mode or "off").strip().lower()
    if mode in {"", "off", "0", "false", "none"}:
        return None

    provider = provider or "openai"
    parts: dict[str, str] = {
        "mode": mode,
        "provider": _safe_segment(provider),
        "model": _safe_segment(model),
    }
    if mode == "agent":
        if not agent_type:
            return None
        parts["agent"] = _safe_segment(agent_type)
    elif mode == "tenant_agent":
        if not tenant_id or not agent_type:
            return None
        parts["tenant"] = _safe_segment(tenant_id)
        parts["agent"] = _safe_segment(agent_type)
    elif mode == "conversation":
        if not tenant_id or not conv_id:
            return None
        parts["tenant"] = _safe_segment(tenant_id)
        parts["user"] = _safe_segment(user_id)
        parts["conv"] = _safe_segment(conv_id)
    else:
        raise ValueError(f"Unsupported OPENAI_PROMPT_CACHE_KEY_MODE: {mode}")

    raw = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return "pc:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _is_official_openai(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host == "api.openai.com"


def should_inject_openai_prompt_cache(
    *,
    base_url: str,
    extra: Mapping[str, Any] | None = None,
    default_params: Mapping[str, Any] | None = None,
) -> bool:
    if not _env_bool("PROMPT_CACHE_ENABLED", False):
        return False
    extra = extra or {}
    default_params = default_params or {}
    explicit_provider = str(
        extra.get("prompt_cache_provider")
        or default_params.get("prompt_cache_provider")
        or os.getenv("OPENAI_PROMPT_CACHE_PROVIDER", "")
    ).strip().lower()
    explicit_supported = (
        _truthy(extra.get("prompt_cache_supported"))
        or _truthy(default_params.get("prompt_cache_supported"))
        or _env_bool("OPENAI_PROMPT_CACHE_SUPPORTED", False)
    )
    if explicit_provider == "openai" or explicit_supported:
        return True
    if _is_official_openai(base_url):
        return True
    return _env_bool("OPENAI_PROMPT_CACHE_ALLOW_COMPATIBLE", False)


def apply_openai_prompt_cache_params(
    payload: MutableMapping[str, Any],
    *,
    model: str,
    base_url: str,
    extra: Mapping[str, Any] | None = None,
    default_params: Mapping[str, Any] | None = None,
) -> None:
    if not should_inject_openai_prompt_cache(base_url=base_url, extra=extra, default_params=default_params):
        return

    retention = str(os.getenv("OPENAI_PROMPT_CACHE_RETENTION", "")).strip()
    if retention:
        if retention not in {"in_memory", "24h"}:
            raise ValueError("OPENAI_PROMPT_CACHE_RETENTION must be empty, in_memory, or 24h")
        payload.setdefault("prompt_cache_retention", retention)

    key_mode = str(os.getenv("OPENAI_PROMPT_CACHE_KEY_MODE", "off")).strip().lower()
    key = build_prompt_cache_key(
        mode=key_mode,
        provider="openai",
        model=model,
        agent_type=str((extra or {}).get("prompt_cache_agent_type") or ""),
        tenant_id=str((extra or {}).get("prompt_cache_tenant_id") or ""),
        user_id=str((extra or {}).get("prompt_cache_user_id") or ""),
        conv_id=str((extra or {}).get("prompt_cache_conv_id") or ""),
    )
    if key:
        payload.setdefault("prompt_cache_key", key)


def anthropic_cache_control_from_env() -> dict[str, Any] | None:
    if not _env_bool("ANTHROPIC_PROMPT_CACHE_ENABLED", False):
        return None
    mode = os.getenv("ANTHROPIC_PROMPT_CACHE_MODE", "auto").strip().lower()
    if mode in {"", "off", "0", "false", "none"}:
        return None
    if mode == "system_explicit":
        raise ValueError(
            "ANTHROPIC_PROMPT_CACHE_MODE=system_explicit is not supported while system prompts are sent as strings"
        )
    if mode != "auto":
        raise ValueError("ANTHROPIC_PROMPT_CACHE_MODE must be auto, system_explicit, or off")

    cache_control: dict[str, Any] = {"type": "ephemeral"}
    ttl = os.getenv("ANTHROPIC_PROMPT_CACHE_TTL", "5m").strip().lower()
    if ttl == "1h":
        cache_control["ttl"] = "1h"
    elif ttl not in {"", "5m"}:
        raise ValueError("ANTHROPIC_PROMPT_CACHE_TTL must be 5m or 1h")
    return cache_control


def prompt_fingerprint(
    *,
    provider: str,
    model: str,
    agent_type: str,
    stable_prefix: str,
    rendered_prompt: str,
    tools: Any = None,
    skill_catalog: Any = None,
    dynamic_flags: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    tools_repr = json.dumps(tools or [], sort_keys=True, ensure_ascii=False, default=str)
    skill_repr = json.dumps(skill_catalog or [], sort_keys=True, ensure_ascii=False, default=str)
    flags = dict(dynamic_flags or {})
    return {
        "provider": provider,
        "model": model,
        "agent_type": agent_type,
        "stable_prefix_sha256": hashlib.sha256(stable_prefix.encode("utf-8")).hexdigest(),
        "rendered_prompt_sha256": hashlib.sha256(rendered_prompt.encode("utf-8")).hexdigest(),
        "tools_schema_sha256": hashlib.sha256(tools_repr.encode("utf-8")).hexdigest(),
        "skill_catalog_sha256": hashlib.sha256(skill_repr.encode("utf-8")).hexdigest(),
        "stable_prefix_chars": len(stable_prefix),
        "estimated_static_prefix_tokens": max(1, len(stable_prefix) // 4) if stable_prefix else 0,
        "dynamic_flags": flags,
    }


# ── Phase 6/7: 轻量 trace 持久化 ────────────────────────────────────────────

def _trace_file_path() -> Path | None:
    raw = os.getenv("PROMPT_CACHE_TRACE_FILE", "logs/prompt_cache_trace.jsonl").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        from pathlib import Path as _Path
        # 相对于项目根（core/ 的父目录）
        path = _Path(__file__).resolve().parent.parent / raw
    return path


def write_prompt_cache_trace(entry: Mapping[str, Any]) -> None:
    """将单次 generation 的 prompt cache trace 追加写入 JSONL 文件。

    调用条件：PROMPT_CACHE_TRACE_ENABLED=1（默认开启），且 trace 中含 cache 指标。
    无副作用：写入失败只记 warning，不抛异常。
    """

    if not _env_bool("PROMPT_CACHE_TRACE_ENABLED", True):
        return

    file_path = _trace_file_path()
    if file_path is None:
        return

    record = {
        "ts": time.time(),
        "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        **{k: v for k, v in entry.items()},
    }

    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with _trace_write_lock:
            with open(file_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        logger.warning("prompt_cache_trace: failed to write to %s", file_path, exc_info=True)
