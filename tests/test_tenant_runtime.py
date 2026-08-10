"""Tests for core.tenant_runtime — TenantRuntimeConfig, TenantRuntimeRegistry, limits."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from core.tenant_runtime import (
    TenantLimitExceeded,
    TenantRuntimeConfig,
    TenantRuntimeRegistry,
    get_tenant_runtime,
    reset_tenant_runtime,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_registry(monkeypatch):
    """Ensure each test starts with a fresh registry and tenant runtime enabled."""
    monkeypatch.setenv("DOCFLOW_TENANT_RUNTIME_ENABLED", "1")
    reset_tenant_runtime()
    yield
    reset_tenant_runtime()


# ---------------------------------------------------------------------------
# TenantRuntimeConfig
# ---------------------------------------------------------------------------


class TestTenantRuntimeConfig:
    def test_default_values(self):
        cfg = TenantRuntimeConfig()
        assert cfg.max_concurrent_llm == 4
        assert cfg.llm_queue_timeout_s == 30.0
        assert cfg.llm_requests_per_minute == 0
        assert cfg.llm_tokens_per_minute == 0
        assert cfg.http_requests_per_minute == 0
        assert cfg.allowed_tools is None
        assert cfg.allowed_models is None
        assert cfg.default_model is None
        assert cfg.temperature is None
        assert cfg.max_tokens is None
        assert cfg.system_prompt_suffix is None
        assert cfg.strict_tools is False
        assert cfg.strict_data_scope is False

    def test_from_dict_partial(self):
        cfg = TenantRuntimeConfig.from_dict({"max_concurrent_llm": 10})
        assert cfg.max_concurrent_llm == 10
        assert cfg.llm_queue_timeout_s == 30.0  # default preserved

    def test_from_dict_ignores_unknown_fields(self):
        cfg = TenantRuntimeConfig.from_dict({"max_concurrent_llm": 3, "bogus": 999})
        assert cfg.max_concurrent_llm == 3
        assert not hasattr(cfg, "bogus")

    def test_from_dict_all_fields(self):
        data = {
            "max_concurrent_llm": 2,
            "llm_queue_timeout_s": 15.0,
            "llm_requests_per_minute": 60,
            "llm_tokens_per_minute": 120000,
            "http_requests_per_minute": 300,
            "allowed_tools": ["search", "read"],
            "allowed_models": ["gpt-4", "gpt-3.5"],
            "default_model": "gpt-3.5",
            "temperature": 0.7,
            "max_tokens": 4096,
            "system_prompt_suffix": "Be concise.",
            "strict_tools": True,
            "strict_data_scope": True,
        }
        cfg = TenantRuntimeConfig.from_dict(data)
        for key, expected in data.items():
            assert getattr(cfg, key) == expected, f"Mismatch on {key}"


# ---------------------------------------------------------------------------
# TenantRuntimeRegistry — config loading
# ---------------------------------------------------------------------------


class TestRegistryConfig:
    def test_load_from_json_basic(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(
            json.dumps(
                {
                    "default": {"max_concurrent_llm": 4},
                    "tenant-a": {"max_concurrent_llm": 2, "system_prompt_suffix": "audit"},
                }
            )
        )
        assert reg.get("tenant-a").max_concurrent_llm == 2
        assert reg.get("tenant-a").system_prompt_suffix == "audit"
        assert reg.get("tenant-a").llm_queue_timeout_s == 30.0  # inherited from default

    def test_load_from_json_default_only(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"max_concurrent_llm": 8}}))
        assert reg.get("any-tenant").max_concurrent_llm == 8

    def test_load_from_json_unknown_tenant_falls_back(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"max_concurrent_llm": 5}}))
        cfg = reg.get("nonexistent")
        assert cfg.max_concurrent_llm == 5

    def test_load_from_json_rejects_non_dict(self):
        reg = TenantRuntimeRegistry()
        with pytest.raises(ValueError):
            reg.load_from_json(json.dumps([1, 2, 3]))

    def test_load_from_json_empty_produces_defaults(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {}}))
        cfg = reg.get("any")
        assert cfg.max_concurrent_llm == 4  # built-in default


# ---------------------------------------------------------------------------
# TenantRuntimeRegistry — LLM concurrency slots
# ---------------------------------------------------------------------------


class TestLLMSlot:
    def test_acquire_and_release(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"max_concurrent_llm": 2}}))

        async def _run():
            await reg.llm_slot("t1")
            reg.llm_slot_release("t1")

        asyncio.run(_run())

    def test_concurrency_limit_blocks(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"max_concurrent_llm": 1}}))

        acquired = []

        async def worker(tid):
            await reg.llm_slot(tid)
            acquired.append(tid)
            await asyncio.sleep(0.2)
            reg.llm_slot_release(tid)

        async def _run():
            task1 = asyncio.create_task(worker("t1"))
            await asyncio.sleep(0.05)  # let task1 acquire
            task2 = asyncio.create_task(worker("t1"))
            await asyncio.sleep(0.1)
            # task2 should still be waiting
            assert len(acquired) == 1
            await task1
            await task2
            assert len(acquired) == 2

        asyncio.run(_run())

    def test_different_tenants_dont_block_each_other(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(
            json.dumps(
                {
                    "default": {"max_concurrent_llm": 1},
                    "tenant-a": {"max_concurrent_llm": 1},
                    "tenant-b": {"max_concurrent_llm": 1},
                }
            )
        )

        acquired = []

        async def worker(tid):
            await reg.llm_slot(tid)
            acquired.append(tid)
            await asyncio.sleep(0.2)
            reg.llm_slot_release(tid)

        async def _run():
            t_a = asyncio.create_task(worker("tenant-a"))
            t_b = asyncio.create_task(worker("tenant-b"))
            await asyncio.sleep(0.15)
            # Both should have acquired since different tenants
            assert len(acquired) == 2
            await t_a
            await t_b

        asyncio.run(_run())

    def test_slot_timeout_raises_tenant_limit_exceeded(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(
            json.dumps({"default": {"max_concurrent_llm": 1, "llm_queue_timeout_s": 0.1}})
        )

        async def _run():
            await reg.llm_slot("t1")  # acquire the only slot
            with pytest.raises(TenantLimitExceeded) as exc_info:
                await reg.llm_slot("t1")  # should timeout
            assert exc_info.value.tenant_id == "t1"
            assert exc_info.value.limit_type == "concurrency"
            reg.llm_slot_release("t1")

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# TenantRuntimeRegistry — RPM / TPM rate limiting
# ---------------------------------------------------------------------------


class TestRateLimits:
    def test_rpm_no_limit_when_zero(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"llm_requests_per_minute": 0}}))

        async def _run():
            for _ in range(100):
                await reg.check_rpm("t1")

        asyncio.run(_run())  # should not raise

    def test_rpm_blocks_when_exceeded(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(
            json.dumps({"default": {"llm_requests_per_minute": 3, "llm_queue_timeout_s": 0.2}})
        )

        async def _run():
            # Consume all 3 slots quickly
            for _ in range(3):
                await reg.check_rpm("t1")
            # 4th should block and timeout
            with pytest.raises(TenantLimitExceeded) as exc_info:
                await reg.check_rpm("t1")
            assert exc_info.value.limit_type == "rpm"

        asyncio.run(_run())

    def test_tpm_no_limit_when_zero(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {"llm_tokens_per_minute": 0}}))

        async def _run():
            await reg.check_tpm("t1", 999999)

        asyncio.run(_run())

    def test_tpm_blocks_when_exceeded(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(
            json.dumps({"default": {"llm_tokens_per_minute": 100, "llm_queue_timeout_s": 0.2}})
        )

        async def _run():
            await reg.check_tpm("t1", 90)  # ok
            with pytest.raises(TenantLimitExceeded) as exc_info:
                await reg.check_tpm("t1", 50)  # 90+50=140 > 100
            assert exc_info.value.limit_type == "tpm"

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# TenantLimitExceeded
# ---------------------------------------------------------------------------


class TestTenantLimitExceeded:
    def test_exception_attributes(self):
        exc = TenantLimitExceeded("tenant-x", "concurrency", "too many")
        assert exc.tenant_id == "tenant-x"
        assert exc.limit_type == "concurrency"
        assert exc.detail == "too many"
        assert "tenant-x" in str(exc)
        assert "concurrency" in str(exc)


@pytest.mark.asyncio
async def test_registry_uses_redis_token_bucket_when_configured(monkeypatch):
    class Bucket:
        def __init__(self):
            self.calls = []

        async def consume(self, key, **kwargs):
            self.calls.append((key, kwargs))
            return True

    bucket = Bucket()
    monkeypatch.setenv("DOCFLOW_TENANT_RUNTIME_ENABLED", "1")
    monkeypatch.setenv("DOCFLOW_TENANT_RATE_LIMIT_BACKEND", "redis")
    reg = TenantRuntimeRegistry()
    reg.load_from_json('{"default":{"llm_requests_per_minute":10,"llm_tokens_per_minute":100}}')
    reg._redis_token_bucket = bucket

    await reg.check_rpm("tenant-a", 2)
    await reg.check_tpm("tenant-a", 20)

    assert bucket.calls[0][0] == "tenant-a:rpm"
    assert bucket.calls[0][1]["capacity"] == 10
    assert bucket.calls[1][0] == "tenant-a:tpm"
    assert bucket.calls[1][1]["amount"] == 20


# ---------------------------------------------------------------------------
# Usage snapshot
# ---------------------------------------------------------------------------


class TestUsageSnapshot:
    def test_returns_zero_for_idle_tenant(self):
        reg = TenantRuntimeRegistry()
        reg.load_from_json(json.dumps({"default": {}}))
        snap = reg.usage_snapshot("any")
        assert snap["tenant_id"] == "any"
        assert snap["current_rpm"] == 0
        assert snap["current_tpm"] == 0


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------


class TestSingleton:
    def test_get_tenant_runtime_returns_same_instance(self):
        r1 = get_tenant_runtime()
        r2 = get_tenant_runtime()
        assert r1 is r2

    def test_reset_clears_singleton(self):
        r1 = get_tenant_runtime()
        reset_tenant_runtime()
        r2 = get_tenant_runtime()
        assert r1 is not r2
