import pytest

from agents.base import BaseAgent, Request, _join_reasoning_parts
from agents.context_builder import ContextBuilder
from agents.types import AgentType
from core.llm_client import AsyncLLMMessages, LLMResponse


class FakeAgent(BaseAgent):
    agent_type = AgentType.GENERAL
    system_prompt = "Test"


class StreamMessages:
    def __init__(self, batches):
        self._batches = list(batches)
        self.calls = []

    async def create_stream(self, **kwargs):
        self.calls.append(kwargs)
        batch = self._batches.pop(0)
        for event in batch:
            yield event


class StreamClient:
    def __init__(self, batches):
        self.messages = StreamMessages(batches)


class FakeToolManager:
    def get_function_definitions_for_agent(self, agent_type, context=None):
        return [{
            "type": "function",
            "function": {
                "name": "doc_search",
                "description": "Search docs",
                "parameters": {"type": "object", "properties": {}},
            },
        }]

    async def call(self, name, params, context=None, request=None):
        class Result:
            success = True
            data = {"result": "ok"}
            cached = False
            latency_ms = 1.0
        return Result()


def test_llm_response_parses_reasoning_content():
    raw = {
        "choices": [{
            "message": {
                "content": "answer",
                "reasoning_content": "native reasoning",
            },
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 3,
            "completion_tokens": 5,
            "completion_tokens_details": {"reasoning_tokens": 2},
        },
    }

    response = LLMResponse.from_raw(raw)

    assert response.content[0].text == "answer"
    assert response.content[0].reasoning == "native reasoning"
    assert response.usage["input_tokens"] == 3
    assert response.usage["output_tokens"] == 5
    assert response.usage["prompt_tokens"] == 3
    assert response.usage["completion_tokens"] == 5
    assert response.usage["reasoning_tokens"] == 2


def test_normalize_messages_strips_reasoning_content():
    messages = AsyncLLMMessages._normalize_messages([
        {
            "role": "assistant",
            "content": "visible answer",
            "reasoning_content": "must not be sent back",
        },
    ])

    assert messages == [{"role": "assistant", "content": "visible answer"}]


def test_context_compactor_strips_reasoning_content_before_compaction():
    messages = [
        {"role": "assistant", "content": "a", "reasoning_content": "hidden"},
        {"role": "user", "content": "b", "reasoning_content": "hidden"},
    ]

    event = ContextBuilder().reactive_compact(messages, max_messages=4)

    assert event.omitted_count == 0
    assert all("reasoning_content" not in message for message in messages)


def test_join_reasoning_parts_filters_empty_and_limits():
    assert _join_reasoning_parts([" a ", None, "", "a", "b"]) == "a\n\n---\n\nb"
    assert _join_reasoning_parts(["abcdef"], limit=3) == "abc…(思考内容已截断)"


@pytest.mark.asyncio
async def test_react_stream_does_not_emit_answer_delta_until_final_answer():
    batches = [
        [
            {"type": "reasoning", "delta": "plan tool"},
            {"type": "content", "delta": "I should search first."},
            {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": "call_1",
                    "name": "doc_search",
                    "arguments": {"query": "x"},
                }],
                "finish_reason": "tool_calls",
            },
            {"type": "done", "finish_reason": "tool_calls"},
        ],
        [
            {"type": "reasoning", "delta": "final plan"},
            {"type": "content", "delta": "Final answer."},
            {"type": "done", "finish_reason": "stop", "usage": {"output_tokens": 4}},
        ],
    ]
    agent = FakeAgent(client=StreamClient(batches), model="test")
    agent.inject_tool_manager(FakeToolManager())

    thought_deltas = []
    answer_deltas = []

    async def on_thought(delta: str):
        thought_deltas.append(delta)

    async def on_answer(delta: str):
        answer_deltas.append(delta)

    response = await agent.handle(
        Request(message="need docs", user_id="u1", conv_id="c1"),
        on_thought_delta=on_thought,
        on_answer_delta=on_answer,
    )

    assert response.success is True
    assert response.content == "Final answer."
    assert answer_deltas == ["Final answer."]
    assert thought_deltas == ["plan tool", "final plan"]
    assert "plan tool" in (response.reasoning_content or "")
    assert "final plan" in (response.reasoning_content or "")
    assert response.react_traces
    assert response.react_traces[0].reasoning_content == "plan tool"
    assert response.react_traces[-1].reasoning_content == "final plan"
