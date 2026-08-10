from agents.cost_tracker import CostTracker
from core.llm_client import LLMResponse, _normalize_usage


def test_openai_usage_preserves_cached_tokens():
    usage = _normalize_usage({
        "prompt_tokens": 2048,
        "completion_tokens": 128,
        "prompt_tokens_details": {"cached_tokens": 1536},
    })

    assert usage["input_tokens"] == 2048
    assert usage["output_tokens"] == 128
    assert usage["prompt_tokens"] == 2048
    assert usage["completion_tokens"] == 128
    assert usage["cached_input_tokens"] == 1536


def test_anthropic_usage_preserves_cache_read_create_tokens():
    usage = _normalize_usage({
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": 300,
        "cache_creation_input_tokens": 100,
    })

    assert usage["prompt_tokens"] == 100
    assert usage["completion_tokens"] == 20
    assert usage["cache_read_input_tokens"] == 300
    assert usage["cache_creation_input_tokens"] == 100
    assert usage["total_input_tokens"] == 500


def test_anthropic_nested_cache_creation_tokens_are_summed():
    usage = _normalize_usage({
        "input_tokens": 50,
        "output_tokens": 10,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 40,
            "ephemeral_1h_input_tokens": 60,
        },
    })

    assert usage["cache_creation_input_tokens"] == 100
    assert usage["total_input_tokens"] == 150


def test_llm_response_keeps_prompt_cache_usage():
    response = LLMResponse.from_raw({
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 1200,
            "completion_tokens": 80,
            "prompt_tokens_details": {"cached_tokens": 1024},
        },
    })

    assert response.usage["cached_input_tokens"] == 1024
    assert response.usage["prompt_tokens"] == 1200
    assert response.usage["completion_tokens"] == 80


def test_cost_tracker_falls_back_to_input_output_tokens():
    tracker = CostTracker(max_tokens_per_request=10000, daily_budget_alert=100.0)

    record = tracker.record(
        step="agent:general",
        model="gpt-4o-mini",
        usage={"input_tokens": 1000, "output_tokens": 200},
        latency_ms=10.0,
    )

    assert record.prompt_tokens == 1000
    assert record.completion_tokens == 200
    assert record.estimated_cost > 0
