from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import api.main as main
from agents.types import AgentType
from storage.document_store import DocumentStore


class FakeMemoryContext:
    short_term_messages = []

    def to_prompt_text(self) -> str:
        return ""


class FakeMemory:
    def __init__(self) -> None:
        self.messages = []

    async def get_context(self, user_id: str, conv_id: str, query: str = "") -> FakeMemoryContext:
        return FakeMemoryContext()

    async def add_message(self, user_id: str, conv_id: str, role, content: str, **kwargs) -> None:
        self.messages.append((user_id, conv_id, role, content, kwargs.get("metadata")))

    async def update_profile(self, user_id: str, conv_id: str) -> None:
        return None


class FakeStreamingOrchestrator:
    def __init__(self) -> None:
        self.requests = []

    async def run(
        self,
        req,
        cancel_event=None,
        on_thought_delta=None,
        on_answer_delta=None,
    ):
        self.requests.append(req)
        if on_thought_delta:
            await on_thought_delta("thinking ")
        if on_answer_delta:
            await on_answer_delta("answer")
        return SimpleNamespace(
            response="final answer",
            intent=None,
            agent_type=AgentType.GENERAL,
            escalated=False,
            latency_ms=12.5,
            agent_outputs=[],
            react_traces=[],
            reasoning_content="hidden reasoning",
            request_id=req.request_id,
        )


class FakeFailingStreamingOrchestrator:
    def __init__(self) -> None:
        self.requests = []

    async def run(
        self,
        req,
        cancel_event=None,
        on_thought_delta=None,
        on_answer_delta=None,
    ):
        self.requests.append(req)
        return SimpleNamespace(
            response="generic failure",
            intent=None,
            agent_type=AgentType.GENERAL,
            escalated=False,
            latency_ms=20.0,
            agent_outputs=[
                SimpleNamespace(success=False, error="401 unauthorized api key"),
            ],
            react_traces=[],
            reasoning_content=None,
            request_id=req.request_id,
        )


class FakeToolManager:
    def __init__(self):
        self.calls = []

    async def call(self, name, params, **kwargs):
        self.calls.append({"name": name, "params": params, **kwargs})
        return SimpleNamespace(
            success=True,
            data=[{"doc_id": params.get("doc_id"), "content": "document chunk"}],
            error=None,
            cached=False,
            reranked=False,
        )


class FakeModelConfig:
    name = "cjb_v1"
    provider = "cjb_v1"
    capabilities = ["chat"]
    model_id = "cjb_v1"


class FakeModelRegistry:
    def __init__(self) -> None:
        self.config = FakeModelConfig()

    def list_all(self):
        return [self.config]

    def get(self, name: str):
        return self.config if name == self.config.name else None

    def get_default(self):
        return self.config

    def validate(self, name: str) -> bool:
        return name == self.config.name


def _parse_sse(raw: str) -> tuple[str, dict]:
    event_type = ""
    payload = {}
    for line in raw.strip().splitlines():
        if line.startswith("event:"):
            event_type = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            payload = json.loads(line.split(":", 1)[1].strip())
    return event_type, payload


@pytest.mark.asyncio
async def test_stream_chat_emits_reasoning_and_answer_deltas(monkeypatch):
    fake_memory = FakeMemory()
    monkeypatch.setenv("REASONING_STREAMING_ENABLED", "1")
    monkeypatch.setattr(main, "_orchestrator", FakeStreamingOrchestrator())
    monkeypatch.setattr(main, "_memory", fake_memory)
    monkeypatch.setattr(main, "_agent_memory", None)

    events = []
    async for raw in main._stream_chat("hello", "user-1", "conv-1"):
        events.append(_parse_sse(raw))

    event_types = [event_type for event_type, _ in events]
    assert "thinking_start" in event_types
    assert "thinking_delta" in event_types
    assert "thinking_end" in event_types
    assert "answer_start" in event_types
    assert "answer_delta" in event_types
    assert "answer_end" in event_types
    assert next(payload for event_type, payload in events if event_type == "thinking_delta")["delta"] == "thinking "
    assert next(payload for event_type, payload in events if event_type == "answer_delta")["delta"] == "answer"

    done_payload = next(payload for event_type, payload in events if event_type == "done")
    assert done_payload["content"] == "final answer"
    assert done_payload["reasoning_content"] == "hidden reasoning"
    assert done_payload["trace_summary"]["latency_ms"] == 12.5

    assert [item[3] for item in fake_memory.messages] == ["hello", "final answer"]


@pytest.mark.asyncio
async def test_chat_stream_forwards_model_selection(monkeypatch):
    captured = {}

    async def fake_stream_chat(message, user_id, conv_id, use_router=False, **kwargs):
        captured.update(
            {
                "message": message,
                "user_id": user_id,
                "conv_id": conv_id,
                "use_router": use_router,
                **kwargs,
            }
        )
        yield await main._sse_event("done", {"content": "ok"})

    monkeypatch.setattr(main, "_stream_chat", fake_stream_chat)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/chat/stream",
            data={
                "message": "hello",
                "user_id": "user-1",
                "conv_id": "conv-1",
                "use_router": "true",
                "model": "cjb_v1",
                "auto_mode": "false",
                "auto_policy": "quality",
                "permission_level": "readonly",
                "web_search_enabled": "true",
            },
        )

    assert response.status_code == 200
    assert captured["message"] == "hello"
    assert captured["user_id"] == "user-1"
    assert captured["conv_id"] == "conv-1"
    assert captured["use_router"] is True
    assert captured["model"] == "cjb_v1"
    assert captured["auto_mode"] is False
    assert captured["auto_policy"] == "quality"
    assert captured["permission_level"] == "readonly"
    assert captured["web_search_enabled"] is True


@pytest.mark.asyncio
async def test_documents_stream_chat_uses_structured_doc_search(monkeypatch, tmp_path):
    fake_memory = FakeMemory()
    fake_tool_manager = FakeToolManager()
    fake_orchestrator = FakeStreamingOrchestrator()
    store = DocumentStore(db_path=str(tmp_path / "docflow.sqlite3"))
    store.create_document(
        doc_id="doc-stream-1",
        title="stream.docx",
        original_filename="stream.docx",
        file_type="docx",
        file_path=str(tmp_path / "stream.docx"),
        status="ready",
        user_id="user-1",
        tenant_id="default",
        conv_id="conv-1",
    )
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-1")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "default")
    monkeypatch.setenv("REASONING_STREAMING_ENABLED", "1")
    monkeypatch.setattr(main, "_orchestrator", fake_orchestrator)
    monkeypatch.setattr(main, "_memory", fake_memory)
    monkeypatch.setattr(main, "_agent_memory", None)
    monkeypatch.setattr(main, "_tool_manager", fake_tool_manager)
    monkeypatch.setattr(main, "_document_store", store)
    monkeypatch.setattr(main, "_model_registry", FakeModelRegistry())
    monkeypatch.setattr(main, "_auto_router", None)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/documents/chat/stream",
            data={
                "message": "summarize this document",
                "user_id": "user-1",
                "conv_id": "conv-1",
                "doc_id": "doc-stream-1",
                "answer_mode": "brief",
                "top_k": "2",
                "model": "cjb_v1",
                "auto_mode": "false",
            },
        )

    assert response.status_code == 200
    assert any(event_type == "done" for event_type, _ in map(_parse_sse, response.text.strip().split("\n\n")) if event_type)
    assert fake_tool_manager.calls[0]["name"] == "doc_search"
    assert fake_tool_manager.calls[0]["params"] == {
        "query": "summarize this document",
        "top_k": 2,
        "doc_id": "doc-stream-1",
        "retrieval_mode": "hybrid",
    }
    assert fake_tool_manager.calls[0]["context"]["doc_id"] == "doc-stream-1"
    assert fake_tool_manager.calls[0]["context"]["tenant_id"] == "default"
    assert fake_orchestrator.requests[0].model == "cjb_v1"
    assert fake_orchestrator.requests[0].allow_model_fallback is False
    assert fake_memory.messages[0][4] == {
        "doc_id": "doc-stream-1",
        "tenant_id": "default",
    }


@pytest.mark.asyncio
async def test_documents_stream_chat_uses_evidence_fallback_on_agent_failure(monkeypatch, tmp_path):
    fake_memory = FakeMemory()
    fake_tool_manager = FakeToolManager()
    fake_orchestrator = FakeFailingStreamingOrchestrator()
    store = DocumentStore(db_path=str(tmp_path / "docflow.sqlite3"))
    store.create_document(
        doc_id="doc-stream-2",
        title="stream.docx",
        original_filename="stream.docx",
        file_type="docx",
        file_path=str(tmp_path / "stream.docx"),
        status="ready",
        user_id="user-1",
        tenant_id="default",
        conv_id="conv-2",
    )
    monkeypatch.setenv("DOCFLOW_DEV_USER_ID", "user-1")
    monkeypatch.setenv("DOCFLOW_DEV_TENANT_ID", "default")
    monkeypatch.setenv("REASONING_STREAMING_ENABLED", "1")
    monkeypatch.setattr(main, "_orchestrator", fake_orchestrator)
    monkeypatch.setattr(main, "_memory", fake_memory)
    monkeypatch.setattr(main, "_agent_memory", None)
    monkeypatch.setattr(main, "_tool_manager", fake_tool_manager)
    monkeypatch.setattr(main, "_document_store", store)
    monkeypatch.setattr(main, "_model_registry", FakeModelRegistry())
    monkeypatch.setattr(main, "_auto_router", None)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/documents/chat/stream",
            data={
                "message": "summarize this document",
                "user_id": "user-1",
                "conv_id": "conv-2",
                "doc_id": "doc-stream-2",
                "answer_mode": "brief",
                "top_k": "2",
                "model": "cjb_v1",
                "auto_mode": "false",
            },
        )

    assert response.status_code == 200
    events = [
        _parse_sse(raw)
        for raw in response.text.strip().split("\n\n")
        if raw.strip()
    ]
    done_payload = next(payload for event_type, payload in events if event_type == "done")
    assert "DeepSeek API" in done_payload["content"]
    assert "document chunk" in done_payload["content"]
    assert done_payload["content"] != "generic failure"
    assert fake_memory.messages[-1][3] == done_payload["content"]
    assert fake_orchestrator.requests[0].allow_model_fallback is False
