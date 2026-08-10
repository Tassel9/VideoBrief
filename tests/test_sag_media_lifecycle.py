from __future__ import annotations

from types import SimpleNamespace

import pytest

import api.main as main


class _FakeKnowledgeBase:
    def get_media_chunks_for_sag(self, *, extraction_id, tenant_id, user_id):
        assert extraction_id == "ext-1"
        assert tenant_id == "tenant-a"
        assert user_id == "user-a"
        return [{
            "source_chunk_id": "media-chunk-1",
            "content": "canonical transcript",
            "heading": "meeting.wav",
            "rank": 0,
            "metadata": {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "doc_id": "doc-a",
                "media_id": "media-a",
                "extraction_id": extraction_id,
            },
        }]


class _FakeSagClient:
    def __init__(self, mode="shadow"):
        self.config = SimpleNamespace(mode=mode)
        self.indexed = None

    async def index_document(self, **payload):
        self.indexed = payload
        return {"chunk_count": len(payload["chunks"])}


@pytest.mark.asyncio
async def test_media_extraction_uses_independent_sag_resource(monkeypatch):
    client = _FakeSagClient()
    monkeypatch.setattr(main, "_document_kb", _FakeKnowledgeBase())
    monkeypatch.setattr(
        main,
        "_document_skill_service",
        SimpleNamespace(_sag_retrieval=client),
    )

    indexed = await main._publish_media_extraction_to_sag(
        asset={
            "media_id": "media-a",
            "doc_id": "doc-a",
            "tenant_id": "tenant-a",
            "user_id": "user-a",
            "filename": "meeting.wav",
            "modality": "audio",
        },
        extraction_row={"extraction_id": "ext-1"},
    )

    assert indexed is True
    assert client.indexed["doc_id"] == "media:media-a:ext-1"
    assert client.indexed["chunks"][0]["metadata"]["doc_id"] == "doc-a"
    assert client.indexed["chunks"][0]["metadata"]["media_id"] == "media-a"


def test_enforce_mode_requires_sag_index_cleanup(monkeypatch):
    monkeypatch.setattr(
        main,
        "_document_skill_service",
        SimpleNamespace(_sag_retrieval=_FakeSagClient(mode="enforce")),
    )
    monkeypatch.delenv("SAG_RAG_INDEX_REQUIRED", raising=False)
    assert main._sag_index_is_required() is True
