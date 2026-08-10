"""Tenant Runtime — per-tenant configuration, rate limiting, and concurrency control.

Provides:
- TenantRuntimeConfig: per-tenant configuration dataclass
- TenantRuntimeRegistry: load/query tenant configs, enforce LLM slots & rate limits
- TenantLimitExceeded: exception for limit violations
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Feature flag
# ---------------------------------------------------------------------------

def _tenant_runtime_enabled() -> bool:
    """Check if tenant runtime features are enabled.

    When DOCFLOW_TENANT_RUNTIME_ENABLED=0 (default), all enforcement
    (semaphore, RPM, TPM) is skipped — backward compatible with single-tenant.
    """
    return os.getenv("DOCFLOW_TENANT_RUNTIME_ENABLED", "0").lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------

class TenantLimitExceeded(Exception):
    """Raised when a tenant exceeds a configured resource limit."""

    def __init__(self, tenant_id: str, limit_type: str, detail: str = ""):
        self.tenant_id = tenant_id
        self.limit_type = limit_type  # "concurrency" | "rpm" | "tpm" | "http"
        self.detail = detail
        super().__init__(f"[{tenant_id}] {limit_type} limit exceeded: {detail}")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class TenantRuntimeConfig:
    """Per-tenant runtime configuration.

    All integer limits set to 0 mean "no limit" (except max_concurrent_llm which
    must be >= 1).
    """

    max_concurrent_llm: int = 4
    llm_queue_timeout_s: float = 30.0
    llm_requests_per_minute: int = 0
    llm_tokens_per_minute: int = 0
    http_requests_per_minute: int = 0
    allowed_tools: Optional[list[str]] = None  # None = allow all
    allowed_models: Optional[list[str]] = None  # None = allow all
    default_model: Optional[str] = None
    temperature: Optional[float] = None  # None = use model/provider default
    max_tokens: Optional[int] = None
    system_prompt_suffix: Optional[str] = None
    strict_tools: bool = False
    strict_data_scope: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> "TenantRuntimeConfig":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


# ---------------------------------------------------------------------------
# Rate limiter helpers (sliding-window, in-process)
# ---------------------------------------------------------------------------

@dataclass
class _RateWindow:
    """Sliding window tracker for RPM / TPM."""

    window_s: float = 60.0
    _timestamps: list[float] = field(default_factory=list)

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_s
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.pop(0)

    def count(self) -> int:
        self._prune(time.monotonic())
        return len(self._timestamps)

    def add(self, count: int = 1, *, now: Optional[float] = None) -> None:
        if now is None:
            now = time.monotonic()
        self._prune(now)
        self._timestamps.extend([now] * count)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class TenantRuntimeRegistry:
    """Singleton registry that loads tenant configs and enforces per-tenant limits."""

    def __init__(self):
        self._configs: dict[str, TenantRuntimeConfig] = {}
        self._default_config: TenantRuntimeConfig = TenantRuntimeConfig()
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._rpm_windows: dict[str, _RateWindow] = {}
        self._tpm_windows: dict[str, _RateWindow] = {}
        self._redis_token_bucket = None
        self._initialized = False

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    def load_from_json(self, json_str: str) -> None:
        """Parse tenant config from a JSON string.

        Expected shape:
        {
            "default": { ... TenantRuntimeConfig fields ... },
            "tenant-a": { ... overrides ... },
            ...
        }
        """
        data = json.loads(json_str)
        if not isinstance(data, dict):
            raise ValueError("Tenant config JSON must be a dict")

        default_raw = data.pop("default", {})
        self._default_config = TenantRuntimeConfig.from_dict(default_raw)

        self._configs.clear()
        for tenant_id, overrides in data.items():
            cfg = TenantRuntimeConfig.from_dict({**default_raw, **overrides})
            self._configs[tenant_id] = cfg

        self._initialized = True

    def load_from_env(self) -> bool:
        """Load from DOCFLOW_TENANT_RUNTIME_CONFIG or DOCFLOW_TENANT_RUNTIME_CONFIG_PATH.

        Returns True if config was loaded, False if no config source was found.
        """
        json_str = os.getenv("DOCFLOW_TENANT_RUNTIME_CONFIG", "").strip()
        if json_str:
            self.load_from_json(json_str)
            return True

        path = os.getenv("DOCFLOW_TENANT_RUNTIME_CONFIG_PATH", "").strip()
        if path:
            raw = Path(path).read_text(encoding="utf-8")
            self.load_from_json(raw)
            return True

        # No config source → use built-in defaults
        self._default_config = TenantRuntimeConfig()
        self._initialized = True
        return False

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def get(self, tenant_id: str) -> TenantRuntimeConfig:
        """Return the config for *tenant_id*, falling back to default."""
        if not self._initialized:
            self.load_from_env()
        return self._configs.get(tenant_id, self._default_config)

    @property
    def default_config(self) -> TenantRuntimeConfig:
        if not self._initialized:
            self.load_from_env()
        return self._default_config

    # ------------------------------------------------------------------
    # LLM concurrency slots
    # ------------------------------------------------------------------

    async def llm_slot(self, tenant_id: str) -> None:
        """Acquire an LLM concurrency slot for *tenant_id*.

        Blocks (with timeout) if the tenant is at max concurrency.
        Raises TenantLimitExceeded on timeout.
        No-op when DOCFLOW_TENANT_RUNTIME_ENABLED=0.
        """
        if not _tenant_runtime_enabled():
            return
        cfg = self.get(tenant_id)
        max_conc = max(cfg.max_concurrent_llm, 1)
        sem = self._semaphores.get(tenant_id)
        if sem is None:
            sem = asyncio.Semaphore(max_conc)
            self._semaphores[tenant_id] = sem

        try:
            await asyncio.wait_for(sem.acquire(), timeout=cfg.llm_queue_timeout_s)
        except asyncio.TimeoutError:
            logger.warning(
                "tenant_llm_queue_timeout: tenant_id=%s timeout_s=%s",
                tenant_id,
                cfg.llm_queue_timeout_s,
            )
            raise TenantLimitExceeded(
                tenant_id,
                "concurrency",
                f"LLM queue timeout after {cfg.llm_queue_timeout_s}s (max_concurrent={max_conc})",
            )

    def llm_slot_release(self, tenant_id: str) -> None:
        """Release an LLM concurrency slot for *tenant_id*."""
        if not _tenant_runtime_enabled():
            return
        sem = self._semaphores.get(tenant_id)
        if sem is not None:
            sem.release()

    # ------------------------------------------------------------------
    # RPM / TPM rate limiting
    # ------------------------------------------------------------------

    async def check_rpm(self, tenant_id: str, count: int = 1) -> None:
        """Check (and block if needed) RPM limit for *tenant_id*."""
        if not _tenant_runtime_enabled():
            return
        cfg = self.get(tenant_id)
        limit = cfg.llm_requests_per_minute
        if limit <= 0:
            return

        if self._distributed_rate_limits_enabled():
            await self._check_distributed_bucket(
                tenant_id=tenant_id,
                limit_type="rpm",
                capacity=limit,
                amount=count,
                timeout_s=cfg.llm_queue_timeout_s,
            )
            return

        window = self._rpm_windows.get(tenant_id)
        if window is None:
            window = _RateWindow(window_s=60.0)
            self._rpm_windows[tenant_id] = window

        await self._wait_for_window(window, limit, count, cfg.llm_queue_timeout_s, tenant_id, "rpm")
        window.add(count)

    async def check_tpm(self, tenant_id: str, tokens: int) -> None:
        """Check (and block if needed) TPM limit for *tenant_id*."""
        if not _tenant_runtime_enabled():
            return
        cfg = self.get(tenant_id)
        limit = cfg.llm_tokens_per_minute
        if limit <= 0:
            return

        if self._distributed_rate_limits_enabled():
            await self._check_distributed_bucket(
                tenant_id=tenant_id,
                limit_type="tpm",
                capacity=limit,
                amount=tokens,
                timeout_s=cfg.llm_queue_timeout_s,
            )
            return

        window = self._tpm_windows.get(tenant_id)
        if window is None:
            window = _RateWindow(window_s=60.0)
            self._tpm_windows[tenant_id] = window

        await self._wait_for_window(window, limit, tokens, cfg.llm_queue_timeout_s, tenant_id, "tpm")
        window.add(tokens)

    async def _wait_for_window(
        self,
        window: _RateWindow,
        limit: int,
        needed: int,
        timeout_s: float,
        tenant_id: str,
        limit_type: str,
    ) -> None:
        """Spin-wait until *window* has room for *needed* items."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if window.count() + needed <= limit:
                return
            await asyncio.sleep(0.1)
        logger.warning(
            "tenant_%s_exceeded: tenant_id=%s limit=%s current=%s needed=%s",
            limit_type,
            tenant_id,
            limit,
            window.count(),
            needed,
        )
        raise TenantLimitExceeded(
            tenant_id,
            limit_type,
            f"{limit_type.upper()} limit {limit}/min reached (needed {needed}, current {window.count()})",
        )

    @staticmethod
    def _distributed_rate_limits_enabled() -> bool:
        return os.getenv("DOCFLOW_TENANT_RATE_LIMIT_BACKEND", "memory").strip().lower() == "redis"

    def _get_redis_token_bucket(self):
        if self._redis_token_bucket is None:
            from core.redis_token_bucket import RedisTokenBucket

            self._redis_token_bucket = RedisTokenBucket.from_url(
                os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                namespace=os.getenv("DOCFLOW_TENANT_RATE_LIMIT_NAMESPACE", "videobrief:tenant-limits"),
            )
        return self._redis_token_bucket

    async def _check_distributed_bucket(
        self,
        *,
        tenant_id: str,
        limit_type: str,
        capacity: int,
        amount: int,
        timeout_s: float,
    ) -> None:
        try:
            allowed = await self._get_redis_token_bucket().consume(
                f"{tenant_id}:{limit_type}",
                capacity=capacity,
                amount=amount,
                refill_period_seconds=60.0,
                timeout_seconds=timeout_s,
            )
        except Exception as ex:
            if os.getenv("DOCFLOW_TENANT_RUNTIME_FAIL_OPEN", "0").lower() in {"1", "true", "yes", "on"}:
                logger.warning("distributed tenant limiter failed open: %s", ex)
                return
            raise TenantLimitExceeded(tenant_id, limit_type, f"Redis limiter unavailable: {ex}") from ex
        if not allowed:
            raise TenantLimitExceeded(
                tenant_id,
                limit_type,
                f"distributed {limit_type.upper()} token bucket exhausted "
                f"(capacity={capacity}, requested={amount})",
            )

    # ------------------------------------------------------------------
    # Usage snapshot (for observability)
    # ------------------------------------------------------------------

    def usage_snapshot(self, tenant_id: str) -> dict:
        """Return a snapshot of current usage counters for *tenant_id*."""
        rpm = self._rpm_windows.get(tenant_id)
        tpm = self._tpm_windows.get(tenant_id)
        return {
            "tenant_id": tenant_id,
            "current_rpm": rpm.count() if rpm else 0,
            "current_tpm": tpm.count() if tpm else 0,
            "rate_limit_backend": "redis" if self._distributed_rate_limits_enabled() else "memory",
        }


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_registry: Optional[TenantRuntimeRegistry] = None


def get_tenant_runtime() -> TenantRuntimeRegistry:
    """Return the module-level TenantRuntimeRegistry singleton, creating it on first call."""
    global _registry
    if _registry is None:
        _registry = TenantRuntimeRegistry()
        _registry.load_from_env()
    return _registry


def reset_tenant_runtime() -> None:
    """Reset the singleton (for tests)."""
    global _registry
    _registry = None
