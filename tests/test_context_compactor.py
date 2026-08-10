import pytest

from agents.context_compactor import ContextCompactor
from core.context_optimizer import ContextOptimizer


def _tool_span(call_id="call_1", name="doc_search", content="result"):
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


def test_validate_function_call_sequence_ok():
    messages = [{"role": "user", "content": "hi"}] + _tool_span()
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok is True
    assert reason == ""


def test_validate_rejects_orphan_tool():
    messages = [{"role": "tool", "tool_call_id": "call_1", "content": "orphan"}]
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok is False
    assert "orphan_tool" in reason


def test_validate_rejects_missing_tool_result():
    messages = [{
        "role": "assistant",
        "tool_calls": [{"id": "call_1", "function": {"name": "doc_search"}}],
    }]
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok is False
    assert "missing_results" in reason


def test_snip_keeps_total_under_max_and_does_not_split_tool_span(monkeypatch):
    compactor = ContextCompactor()
    messages = [{"role": "user", "content": "start"}]
    for i in range(8):
        messages.extend(_tool_span(f"call_{i}", content=f"result {i}"))
    event = compactor.snip_compact(messages, max_messages=8)

    assert event is not None
    assert len(messages) <= 8
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok, reason
    assistant_ids = {
        tool_call["id"]
        for msg in messages
        if msg.get("role") == "assistant"
        for tool_call in msg.get("tool_calls") or []
    }
    tool_ids = {msg.get("tool_call_id") for msg in messages if msg.get("role") == "tool"}
    assert tool_ids <= assistant_ids


def test_snip_invalid_existing_sequence_fails_safe():
    compactor = ContextCompactor()
    messages = [{"role": "tool", "tool_call_id": "call_1", "content": "orphan"}] * 6
    event = compactor.snip_compact(messages, max_messages=3)
    assert event is not None
    assert event.before_messages == event.after_messages
    assert len(messages) == 6


def test_micro_preserves_persisted_ref():
    messages = []
    for i in range(5):
        messages.extend(_tool_span(f"call_{i}", content=f"result {i}"))
    messages[1]["content"] = '<persisted-output ref="tool_result://req/call/token" tool="doc_search">'
    ContextCompactor._micro_compact_tool_results(messages)
    assert "tool_result://req/call/token" in messages[1]["content"]


def test_tool_result_budget_persists_history_tool_message(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_STORE_DIR", str(tmp_path))
    monkeypatch.setenv("TOOL_RESULT_PERSIST_ENABLED", "1")
    monkeypatch.setenv("TOOL_RESULT_BUDGET_BYTES", "80")

    messages = [{"role": "user", "content": "start"}]
    messages.extend(_tool_span("call_big", content="大结果" * 100))
    compactor = ContextCompactor()
    event = compactor.tool_result_budget(
        messages,
        request_context={"request_id": "req", "user_id": "u", "conv_id": "c"},
    )

    assert event is not None
    assert event.stage == "L3"
    assert "<persisted-output" in messages[-1]["content"]
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok, reason
    assert list((tmp_path / "refs").glob("*.json"))


def test_reactive_compact_keeps_sequence_legal(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_DIR", str(tmp_path))
    compactor = ContextCompactor()
    messages = [{"role": "user", "content": "start"}]
    for i in range(6):
        messages.extend(_tool_span(f"call_{i}", content=f"result {i}"))
    event = compactor.reactive_compact(messages, max_messages=6)

    assert event.omitted_count > 0
    ok, reason = ContextCompactor._validate_function_call_sequence(messages)
    assert ok, reason
    assert list(tmp_path.glob("transcript_*.jsonl"))


@pytest.mark.asyncio
async def test_compact_history_writes_transcript_and_replaces_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_DIR", str(tmp_path))
    compactor = ContextCompactor()
    messages = [{"role": "user", "content": "draft a plan"}] + _tool_span("call_1", content="evidence")

    await compactor.compact_history(messages, focus="plan")

    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert "[Conversation compacted]" in messages[0]["content"]
    assert list(tmp_path.glob("transcript_*.jsonl"))


@pytest.mark.asyncio
async def test_headroom_l25_optimizes_when_token_budget_tight(monkeypatch):
    monkeypatch.setenv("CONTEXT_COMPACTION_PIPELINE_ENABLED", "1")
    monkeypatch.setenv("HEADROOM_ENABLED", "1")
    monkeypatch.setenv("HEADROOM_MODE", "optimize")
    monkeypatch.setenv("HEADROOM_MIN_TOKENS", "1")
    monkeypatch.setenv("HEADROOM_TIMEOUT_MS", "0")

    def fake_load(self):
        def fake_compress(messages, **kwargs):
            return {
                "messages": [
                    {"role": "user", "content": messages[0]["content"]},
                    {"role": "assistant", "content": "compressed-history"},
                ],
                "tokens_before": 100,
                "tokens_after": 20,
                "tokens_saved": 80,
                "compression_ratio": 0.8,
                "transforms_applied": ["fake"],
            }

        return fake_compress, lambda **kwargs: kwargs

    monkeypatch.setattr(ContextOptimizer, "_load_headroom", fake_load)
    compactor = ContextCompactor()
    messages = [
        {"role": "user", "content": "start"},
        {"role": "assistant", "content": "old context " * 80},
    ]

    events = await compactor.compact_message_window(
        messages,
        summary_target_messages=99,
        token_threshold=1,
    )

    assert any(event.stage == "L2.5" and "saved_tokens=80" in event.detail for event in events)
    assert messages[1]["content"] == "compressed-history"


def test_headroom_l25_skips_invalid_tool_sequence(monkeypatch):
    monkeypatch.setenv("HEADROOM_ENABLED", "1")
    monkeypatch.setenv("HEADROOM_MODE", "optimize")
    compactor = ContextCompactor()
    messages = [{"role": "tool", "tool_call_id": "orphan", "content": "x" * 1000}]

    event = compactor.headroom_optimize_messages(messages)

    assert event is not None
    assert event.stage == "L2.5"
    assert "headroom_skipped_invalid_sequence" in event.detail
