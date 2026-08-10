from __future__ import annotations

import asyncio

import pytest

from agents.base import OrchestratorResult, Request
from agents.harness import AgentHarness, HarnessRunStatus
from agents.types import AgentType


def _harness(monkeypatch) -> AgentHarness:
    monkeypatch.setenv("PROMPT_REGISTRY_ENABLED", "0")
    return AgentHarness(
        api_key="test-key",
        base_url="https://example.invalid/v1",
        model="test-model",
    )


@pytest.mark.asyncio
async def test_run_creates_one_safe_capability_snapshot(monkeypatch):
    harness = _harness(monkeypatch)
    request = Request(message="hello", user_id="u1", conv_id="c1")
    calls = []

    async def execute(req, **kwargs):
        calls.append(req.capability_snapshot)
        assert req.run_id.startswith("run_")
        assert harness.inspect(req.run_id).status == HarnessRunStatus.RUNNING
        return OrchestratorResult(
            request_id=req.request_id,
            response="ok",
            agent_type=AgentType.GENERAL,
            intent=None,
        )

    monkeypatch.setattr(harness, "_execute_run", execute)
    result = await harness.run(request)

    assert result.run_id == request.run_id
    assert calls == [request.capability_snapshot]
    snapshot = request.route_trace["harness"]["capability_snapshot"]
    assert snapshot["model_id"] == "test-model"
    assert snapshot["data_namespace"] == "harness-v1"
    rendered = str(snapshot).lower()
    assert "test-key" not in rendered
    assert harness.inspect(request.run_id).status == HarnessRunStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_cancel_sets_shared_run_event(monkeypatch):
    harness = _harness(monkeypatch)
    request = Request(message="wait", user_id="u1", conv_id="c1")
    entered = asyncio.Event()

    async def execute(req, *, cancel_event, **kwargs):
        entered.set()
        await cancel_event.wait()
        raise asyncio.CancelledError()

    monkeypatch.setattr(harness, "_execute_run", execute)
    task = asyncio.create_task(harness.run(request))
    await entered.wait()
    assert harness.cancel(request.run_id) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    assert harness.cancel("missing") is False


@pytest.mark.asyncio
async def test_run_stream_uses_same_run_contract(monkeypatch):
    harness = _harness(monkeypatch)
    request = Request(message="hello", user_id="u1", conv_id="c1")

    async def execute(req, **kwargs):
        return OrchestratorResult(
            request_id=req.request_id,
            response="streamed",
            agent_type=AgentType.GENERAL,
            intent=None,
        )

    monkeypatch.setattr(harness, "_execute_run", execute)
    events = [event async for event in harness.run_stream(request)]
    assert events == [{
        "event": "run.completed",
        "run_id": request.run_id,
        "request_id": request.request_id,
        "response": "streamed",
    }]


@pytest.mark.asyncio
async def test_router_entry_and_resume_use_harness_contract(monkeypatch):
    harness = _harness(monkeypatch)
    request = Request(message="route", user_id="u1", conv_id="c1")

    async def execute_with_router(req, **kwargs):
        assert harness.inspect(req.run_id).status == HarnessRunStatus.RUNNING
        assert req.capability_snapshot is not None
        return OrchestratorResult(
            request_id=req.request_id,
            response="routed",
            agent_type=AgentType.GENERAL,
            intent=None,
        )

    monkeypatch.setattr(harness, "_execute_with_router", execute_with_router)
    result = await harness.run_with_router(request)
    assert result.run_id == request.run_id

    resumed = []

    async def resume_handler(run_id):
        resumed.append(run_id)
        return {"run_id": run_id, "status": "resumed"}

    harness.inject_resume_handler(resume_handler)
    assert await harness.resume(request.run_id) == {
        "run_id": request.run_id,
        "status": "resumed",
    }
    assert resumed == [request.run_id]
