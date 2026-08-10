"""Shared answer-mode output budget helpers."""

from __future__ import annotations

import os
from typing import Any, Mapping

from core.prompt_cache import normalize_usage, prompt_cache_trace


ANSWER_MODE_OUTPUT_TOKENS: dict[str, int] = {
    "brief": 1200,
    "standard": 4096,
    "detailed": 8192,
}


def answer_mode_output_tokens(answer_mode: str | None, default: int = 4096) -> int:
    mode = (answer_mode or "standard").strip().lower()
    return ANSWER_MODE_OUTPUT_TOKENS.get(mode, default)


def effective_output_budget(req: Any, default: int = 4096) -> int:
    """Return the max_tokens value to use for a generation request.

    ``ModelConfig.max_tokens`` is treated as context window elsewhere. It is
    intentionally not used as an output limit here.
    """

    requested = answer_mode_output_tokens(getattr(req, "answer_mode", None), default=default)
    provider_limit = int(os.getenv("LLM_PROVIDER_MAX_OUTPUT_TOKENS", "8192"))
    limits = [requested, provider_limit]

    model_cfg = getattr(req, "model_config", None)
    model_limit = getattr(model_cfg, "max_output_tokens", None)
    if model_limit:
        limits.append(int(model_limit))

    return max(1, min(limits))


def generation_trace(
    *,
    finish_reason: str | None,
    output_tokens: int | None,
    requested_max_tokens: int,
    effective_max_tokens: int,
    length_recovery_attempts: int = 0,
    truncated: bool = False,
    usage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    trace = {
        "finish_reason": finish_reason,
        "output_tokens": output_tokens,
        "requested_max_tokens": requested_max_tokens,
        "effective_max_tokens": effective_max_tokens,
        "length_recovery_attempts": length_recovery_attempts,
        "length_recovered": length_recovery_attempts > 0 and not truncated,
        "truncated": truncated,
    }
    cache_trace = prompt_cache_trace(usage)
    if cache_trace:
        trace["prompt_cache"] = cache_trace
    normalized_usage = normalize_usage(usage)
    if normalized_usage:
        trace["usage"] = normalized_usage
    return trace


def output_tokens_from_usage(usage: Mapping[str, Any] | None) -> int | None:
    if not usage:
        return None
    value = usage.get("output_tokens")
    if value is None:
        value = usage.get("completion_tokens")
    return int(value) if value is not None else None
