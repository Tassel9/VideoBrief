from __future__ import annotations

import httpx
import pytest

from mcp.sag_retrieval import (
    SagRetrievalClient,
    SagRetrievalConfig,
    SagRetrievalError,
    SagRetrievalScope,
    SagScopeViolation,
)


def _scope(**overrides):
    values = {
        "tenant_id": "tenant-a",
        "user_id": "user-a",
        "conv_id": "conv-a",
        "allowed_doc_ids": ["doc-a"],
        "allowed_media_ids": ["media-a"],
    }
    values.update(overrides)
    return SagRetrievalScope.build(**values)


def _client(handler, *, mode="enforce"):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://sag")
    config = SagRetrievalConfig(mode=mode, base_url="http://sag", service_token="test-token")
    return SagRetrievalClient(config, client=http), http


def test_scope_requires_tenant_and_explicit_doc_replaces_allowlist():
    with pytest.raises(SagScopeViolation, match="tenant_id"):
        SagRetrievalScope.build(tenant_id="")

    scope = _scope(explicit_doc_id="doc-explicit", allowed_doc_ids=["doc-a", "doc-b"])
    assert scope.allowed_doc_ids == ("doc-explicit",)
    assert scope.to_payload()["explicit_doc_id"] == "doc-explicit"


def test_scope_fingerprint_is_stable_and_contains_no_plain_identifiers():
    first = _scope()
    second = _scope()
    assert first.fingerprint() == second.fingerprint()
    assert "tenant-a" not in first.fingerprint()
    assert len(first.fingerprint()) == 16


@pytest.mark.asyncio
async def test_search_sends_server_scope_and_normalizes_results():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("Authorization")
        seen["fingerprint"] = request.headers.get("X-DocFlow-Scope-Fingerprint")
        seen["payload"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "source_chunk_id": "chunk-a",
                        "content": "authorized evidence",
                        "score": 0.91,
                        "tenant_id": "tenant-a",
                        "user_id": "user-a",
                        "doc_id": "doc-a",
                    }
                ]
            },
        )

    client, http = _client(handler)
    try:
        results = await client.search(query="跨文档问题", scope=_scope(), top_k=5, strategy="multi")
    finally:
        await http.aclose()

    assert seen["authorization"] == "Bearer test-token"
    assert seen["fingerprint"] == _scope().fingerprint()
    assert '"allowed_doc_ids":["doc-a"]' in seen["payload"].replace(" ", "")
    assert results[0]["metadata"]["source_chunk_id"] == "chunk-a"
    assert results[0]["retrieval_mode"] == "sag_multi"


@pytest.mark.asyncio
async def test_search_rejects_any_out_of_scope_result_instead_of_post_filtering():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "source_chunk_id": "chunk-b",
                        "content": "must not escape",
                        "score": 0.99,
                        "tenant_id": "tenant-a",
                        "doc_id": "doc-b",
                    }
                ]
            },
        )

    client, http = _client(handler)
    try:
        with pytest.raises(SagScopeViolation, match="outside the authorized scope"):
            await client.search(query="query", scope=_scope(), top_k=5)
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_search_preserves_effective_vector_mode_after_multi_fallback():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "strategy": "multi",
                "results": [
                    {
                        "source_chunk_id": "chunk-a",
                        "score": 0.88,
                        "metadata": {
                            "tenant_id": "tenant-a",
                            "user_id": "user-a",
                            "doc_id": "doc-a",
                            "retrieval_mode": "sag_vector",
                        },
                    }
                ],
            },
        )

    client, http = _client(handler)
    try:
        results = await client.search(query="query", scope=_scope(), top_k=5, strategy="multi")
    finally:
        await http.aclose()

    assert results[0]["retrieval_mode"] == "sag_vector"


@pytest.mark.asyncio
async def test_search_rejects_result_owned_by_another_user():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "source_chunk_id": "chunk-a",
                        "content": "must not cross user boundary",
                        "score": 0.99,
                        "tenant_id": "tenant-a",
                        "user_id": "user-b",
                        "doc_id": "doc-a",
                    }
                ]
            },
        )

    client, http = _client(handler)
    try:
        with pytest.raises(SagScopeViolation, match="outside the authorized scope"):
            await client.search(query="query", scope=_scope(), top_k=5)
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_empty_conversation_scope_does_not_call_sag():
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"results": []})

    client, http = _client(handler)
    try:
        result = await client.search(
            query="query",
            scope=_scope(allowed_doc_ids=[], allowed_media_ids=[]),
            top_k=5,
        )
    finally:
        await http.aclose()
    assert result == []
    assert not called


@pytest.mark.asyncio
async def test_transport_errors_are_redacted():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret backend detail")

    client, http = _client(handler)
    try:
        with pytest.raises(SagRetrievalError) as error:
            await client.search(query="query", scope=_scope(), top_k=5)
    finally:
        await http.aclose()
    assert "secret backend detail" not in str(error.value)


def test_config_rejects_enabled_mode_without_url(monkeypatch):
    monkeypatch.setenv("SAG_RAG_MODE", "enforce")
    monkeypatch.delenv("SAG_RAG_URL", raising=False)
    with pytest.raises(ValueError, match="SAG_RAG_URL"):
        SagRetrievalConfig.from_env()


@pytest.mark.asyncio
async def test_index_and_delete_use_private_bearer_boundary():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"chunk_count": 1, "event_count": 0})
        return httpx.Response(200, json={"deleted": True})

    client, http = _client(handler)
    try:
        indexed = await client.index_document(
            tenant_id="tenant-a",
            user_id="user-a",
            doc_id="doc/a",
            title="Document",
            file_type="pdf",
            chunks=[{"source_chunk_id": "chunk-a", "content": "evidence", "rank": 0}],
        )
        deleted = await client.delete_document(tenant_id="tenant-a", doc_id="doc/a")
    finally:
        await http.aclose()

    assert indexed["chunk_count"] == 1
    assert deleted is True
    assert all(request.headers["Authorization"] == "Bearer test-token" for request in requests)
    assert requests[1].url.raw_path.endswith(b"/tenant-a/doc%2Fa")
