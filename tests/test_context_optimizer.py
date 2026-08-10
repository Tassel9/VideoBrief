from dataclasses import dataclass

from core.context_optimizer import (
    ContextOptimizationMode,
    ContextOptimizer,
    ContextOptimizerConfig,
)


@dataclass
class _FakeCompressResult:
    messages: list
    tokens_before: int
    tokens_after: int
    tokens_saved: int
    compression_ratio: float
    transforms_applied: list


def _config(mode=ContextOptimizationMode.OPTIMIZE):
    return ContextOptimizerConfig(
        enabled=True,
        mode=mode,
        min_tokens=1,
        timeout_ms=0,
        kompress_model="disabled",
        compress_system_messages=False,
        protect_recent=4,
    )


def test_disabled_optimizer_is_noop(monkeypatch):
    monkeypatch.setenv("HEADROOM_ENABLED", "0")
    result = ContextOptimizer().optimize_text("x" * 1000, object_type="tool")

    assert result.used_compressed is False
    assert result.optimized_text == "x" * 1000
    assert result.reason == "disabled"


def test_audit_mode_records_savings_without_replacing_text():
    def fake_compress(messages, **kwargs):
        return _FakeCompressResult(
            messages=[{"role": "assistant", "content": "compressed"}],
            tokens_before=100,
            tokens_after=20,
            tokens_saved=80,
            compression_ratio=0.8,
            transforms_applied=["fake"],
        )

    result = ContextOptimizer(
        _config(ContextOptimizationMode.AUDIT),
        compress_func=fake_compress,
        config_factory=lambda **kwargs: kwargs,
    ).optimize_text("original " * 50, object_type="tool")

    assert result.used_compressed is False
    assert result.optimized_text == "original " * 50
    assert result.saved_tokens == 80
    assert result.reason == "audit"
    assert "original original" not in str(result.trace_metadata())


def test_optimize_mode_replaces_when_tokens_drop():
    def fake_compress(messages, **kwargs):
        return {
            "messages": [{"role": "assistant", "content": "compressed"}],
            "tokens_before": 100,
            "tokens_after": 10,
            "tokens_saved": 90,
            "compression_ratio": 0.9,
            "transforms_applied": ["fake"],
        }

    result = ContextOptimizer(
        _config(ContextOptimizationMode.OPTIMIZE),
        compress_func=fake_compress,
        config_factory=lambda **kwargs: kwargs,
    ).optimize_text("original " * 50, object_type="tool")

    assert result.used_compressed is True
    assert result.optimized_text == "compressed"
    assert result.trace_metadata()["used_compressed"] is True


def test_schema_change_fails_open_for_messages():
    def fake_compress(messages, **kwargs):
        return {
            "messages": [{"role": "assistant", "content": "only one"}],
            "tokens_before": 100,
            "tokens_after": 10,
            "tokens_saved": 90,
            "compression_ratio": 0.9,
            "transforms_applied": ["fake"],
        }

    messages = [
        {"role": "assistant", "content": "call", "tool_calls": [{"id": "call_1"}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "result"},
    ]
    result = ContextOptimizer(
        _config(ContextOptimizationMode.OPTIMIZE),
        compress_func=fake_compress,
        config_factory=lambda **kwargs: kwargs,
    ).optimize_messages(messages, object_type="message_window")

    assert result.used_compressed is False
    assert result.reason == "schema_changed"
    assert result.optimized_messages is None


def test_config_factory_disables_kompress():
    seen = {}

    def fake_config(**kwargs):
        seen.update(kwargs)
        return kwargs

    def fake_compress(messages, **kwargs):
        return {
            "messages": [{"role": "assistant", "content": "compressed"}],
            "tokens_before": 10,
            "tokens_after": 5,
            "tokens_saved": 5,
            "compression_ratio": 0.5,
            "transforms_applied": ["fake"],
        }

    ContextOptimizer(
        _config(ContextOptimizationMode.OPTIMIZE),
        compress_func=fake_compress,
        config_factory=fake_config,
    ).optimize_text("original " * 10, object_type="tool")

    assert seen["kompress_model"] == "disabled"
    assert seen["compress_system_messages"] is False

