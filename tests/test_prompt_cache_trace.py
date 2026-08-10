from agents.output_budget import generation_trace


def test_generation_trace_includes_openai_prompt_cache_metrics():
    trace = generation_trace(
        finish_reason="stop",
        output_tokens=80,
        requested_max_tokens=4096,
        effective_max_tokens=4096,
        usage={
            "input_tokens": 2048,
            "output_tokens": 80,
            "prompt_tokens": 2048,
            "completion_tokens": 80,
            "cached_input_tokens": 1024,
        },
    )

    prompt_cache = trace["prompt_cache"]
    assert prompt_cache["cached_input_tokens"] == 1024
    assert prompt_cache["cache_hit_ratio"] == 0.5


def test_generation_trace_includes_anthropic_prompt_cache_metrics():
    trace = generation_trace(
        finish_reason="stop",
        output_tokens=20,
        requested_max_tokens=4096,
        effective_max_tokens=4096,
        usage={
            "input_tokens": 100,
            "output_tokens": 20,
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "cache_read_input_tokens": 300,
            "cache_creation_input_tokens": 100,
        },
    )

    prompt_cache = trace["prompt_cache"]
    assert prompt_cache["cache_read_input_tokens"] == 300
    assert prompt_cache["cache_creation_input_tokens"] == 100
    assert prompt_cache["cache_hit_ratio"] == 0.6


def test_generation_trace_omits_prompt_cache_without_cache_metrics():
    trace = generation_trace(
        finish_reason="stop",
        output_tokens=20,
        requested_max_tokens=4096,
        effective_max_tokens=4096,
        usage={
            "input_tokens": 100,
            "output_tokens": 20,
            "prompt_tokens": 100,
            "completion_tokens": 20,
        },
    )

    assert "prompt_cache" not in trace
    assert trace["usage"]["input_tokens"] == 100
    assert trace["usage"]["output_tokens"] == 20
    assert trace["usage"]["total_tokens"] == 120
