import pytest

from core.context_optimizer import ContextOptimizer
from core.tool_result_store import (
    format_tool_observation,
    persist_tool_result,
    read_tool_result_ref,
)


class _Result:
    success = True
    cached = False
    latency_ms = 1.0

    def __init__(self, data):
        self.data = data


def test_persist_and_read_tool_result_ref(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_STORE_DIR", str(tmp_path))
    text = "abcdef" * 200

    item = persist_tool_result(
        text,
        tool_name="doc_search",
        tool_call_id="call_1",
        request_id="req1",
        user_id="u1",
        conv_id="c1",
        session_key="s1",
        preview_chars=20,
    )

    first = read_tool_result_ref(
        item.ref,
        offset=0,
        limit=30,
        user_id="u1",
        conv_id="c1",
        session_key="s1",
    )
    assert first["content"] == text[:30]
    assert first["truncated"] is True
    assert first["next_offset"] == 30

    second = read_tool_result_ref(
        item.ref,
        offset=first["next_offset"],
        limit=50,
        user_id="u1",
        conv_id="c1",
        session_key="s1",
    )
    assert second["content"] == text[30:80]


def test_read_tool_result_rejects_invalid_or_cross_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_STORE_DIR", str(tmp_path))
    item = persist_tool_result(
        "secret",
        tool_name="doc_search",
        tool_call_id="call_1",
        request_id="req1",
        user_id="u1",
        conv_id="c1",
    )

    with pytest.raises(ValueError):
        read_tool_result_ref("../secret", user_id="u1", conv_id="c1")
    with pytest.raises(PermissionError):
        read_tool_result_ref(item.ref, user_id="u2", conv_id="c1")
    with pytest.raises(PermissionError):
        read_tool_result_ref(item.ref, user_id="u1", conv_id="c2")


def test_format_tool_observation_persists_large_result_and_slims_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_STORE_DIR", str(tmp_path))
    monkeypatch.setenv("TOOL_RESULT_PERSIST_ENABLED", "1")
    monkeypatch.setenv("MAX_TOOL_RESULT_CHARS", "50")
    monkeypatch.setenv("TOOL_RESULT_PREVIEW_CHARS", "12")
    data = {"text": "x" * 200}

    formatted = format_tool_observation(
        _Result(data),
        tool_name="doc_search",
        tool_call_id="call_1",
        request_context={"request_id": "req1", "user_id": "u1", "conv_id": "c1"},
    )

    assert formatted.persisted is True
    assert "<persisted-output" in formatted.content
    assert formatted.trace_data["persisted"] is True
    assert formatted.trace_data["ref"].startswith("tool_result://")
    assert "x" * 100 not in str(formatted.trace_data)


def test_format_tool_observation_read_tool_result_does_not_recurse(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_STORE_DIR", str(tmp_path))
    monkeypatch.setenv("TOOL_RESULT_PERSIST_ENABLED", "1")
    monkeypatch.setenv("MAX_TOOL_RESULT_CHARS", "20")

    formatted = format_tool_observation(
        _Result({"content": "x" * 200}),
        tool_name="read_tool_result",
        tool_call_id="call_read",
        request_context={"request_id": "req1", "user_id": "u1", "conv_id": "c1"},
    )

    assert formatted.persisted is False
    assert "<persisted-output" not in formatted.content


def test_format_tool_observation_uses_headroom_for_prompt_only(monkeypatch):
    monkeypatch.setenv("HEADROOM_ENABLED", "1")
    monkeypatch.setenv("HEADROOM_MODE", "optimize")
    monkeypatch.setenv("HEADROOM_COMPRESS_TOOL_OUTPUTS", "1")
    monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")
    monkeypatch.setenv("HEADROOM_TIMEOUT_MS", "0")
    original = "secret-log-line " * 80

    def fake_load(self):
        def fake_compress(messages, **kwargs):
            return {
                "messages": [{"role": "assistant", "content": "compressed-log"}],
                "tokens_before": 100,
                "tokens_after": 10,
                "tokens_saved": 90,
                "compression_ratio": 0.9,
                "transforms_applied": ["fake"],
            }

        return fake_compress, lambda **kwargs: kwargs

    monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)

    formatted = format_tool_observation(
        _Result(original),
        tool_name="run_command",
        tool_call_id="call_1",
        request_context={"request_id": "req1", "user_id": "u1", "conv_id": "c1"},
    )

    assert formatted.content == "compressed-log"
    assert formatted.trace_data["context_optimization"]["used_compressed"] is True
    assert formatted.trace_data["context_optimization"]["saved_tokens"] == 90
    assert original not in str(formatted.trace_data)


def test_format_tool_observation_keeps_read_tool_result_uncompressed(monkeypatch):
    monkeypatch.setenv("HEADROOM_ENABLED", "1")
    monkeypatch.setenv("HEADROOM_MODE", "optimize")
    monkeypatch.setenv("HEADROOM_COMPRESS_TOOL_OUTPUTS", "1")
    monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")

    def fake_load(self):
        raise AssertionError("read_tool_result must not call Headroom")

    monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)
    formatted = format_tool_observation(
        _Result("full-result " * 50),
        tool_name="read_tool_result",
        tool_call_id="call_read",
        request_context={"request_id": "req1", "user_id": "u1", "conv_id": "c1"},
    )

    assert "full-result" in formatted.content
    assert "compressed" not in formatted.content
