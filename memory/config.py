"""Single source of truth for memory lifecycle and compaction settings."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class MemoryConfig:
    """Runtime memory settings shared by managers, policies and workers.

    Environment variables are read exactly once by :meth:`from_env`, so a
    single MemoryManager instance cannot observe conflicting thresholds.
    """

    stm_compress_at: int = 12
    summary_target_messages: int = 12
    max_recent_messages: int = 5
    max_context_tokens: int = 50_000
    emergency_keep_messages: int = 4
    episodic_max_per_user: int = 100
    profile_max_per_user: int = 50
    agent_memory_ttl_hours: int = 72
    importance_threshold: float = 0.8
    evicted_retention_days: int = 30
    maintenance_interval_minutes: int = 60

    @classmethod
    def from_env(cls) -> "MemoryConfig":
        return cls(
            stm_compress_at=_env_int("STM_COMPRESS_AT", cls.stm_compress_at, minimum=1),
            summary_target_messages=_env_int(
                "SUMMARY_TARGET_MESSAGES", cls.summary_target_messages, minimum=1
            ),
            max_recent_messages=_env_int(
                "MEMORY_MAX_RECENT_MESSAGES", cls.max_recent_messages, minimum=1
            ),
            max_context_tokens=_env_int(
                "MEMORY_MAX_CONTEXT_TOKENS", cls.max_context_tokens, minimum=1
            ),
            emergency_keep_messages=_env_int(
                "MEMORY_EMERGENCY_KEEP_MESSAGES", cls.emergency_keep_messages, minimum=1
            ),
            episodic_max_per_user=_env_int(
                "EPISODIC_MAX_PER_USER", cls.episodic_max_per_user, minimum=1
            ),
            profile_max_per_user=_env_int(
                "PROFILE_MAX_PER_USER", cls.profile_max_per_user, minimum=1
            ),
            agent_memory_ttl_hours=_env_int(
                "AGENT_MEMORY_DEFAULT_TTL_HOURS", cls.agent_memory_ttl_hours
            ),
            importance_threshold=_env_float(
                "MEMORY_IMPORTANCE_PROTECTION_THRESHOLD", cls.importance_threshold
            ),
            evicted_retention_days=_env_int(
                "MEMORY_EVICTED_RETENTION_DAYS", cls.evicted_retention_days
            ),
            maintenance_interval_minutes=_env_int(
                "MEMORY_MAINTENANCE_INTERVAL_MINUTES",
                _env_int(
                    "AGENT_MEMORY_CLEANUP_INTERVAL_MINUTES",
                    cls.maintenance_interval_minutes,
                    minimum=1,
                ),
                minimum=1,
            ),
        )
