from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.sag_retrieval.app import create_app
from services.sag_retrieval.config import SagServiceSettings
from services.sag_retrieval.schemas import SearchScope
from services.sag_retrieval.scope import (
    article_id_for_document,
    sag_chunk_id,
    scope_fingerprint,
    source_config_id_for_tenant,
)


def _settings() -> SagServiceSettings:
    return SagServiceSettings(
        mysql_host="mysql",
        mysql_port=3306,
        mysql_user="docflow",
        mysql_password="secret",
        mysql_database="docflow",
        es_url="http://elasticsearch:9200",
        llm_api_key="llm-secret",
        llm_model="test-model",
        llm_base_url="http://llm.test/v1",
        embedding_model="test-embedding",
        embedding_api_key="embedding-secret",
        embedding_base_url="http://embedding.test/v1",
        service_token="service-secret",
        extraction_enabled=False,
    )


class _FakeRuntime:
    def __init__(self) -> None:
        self.started = False
        self.closed = False
        self.search_request = None
        self.index_request = None
        self.deleted = None
        self.is_ready = True

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def ready(self) -> bool:
        return self.is_ready

    async def search(self, request):
        self.search_request = request
        return [
            {
                "source_chunk_id": "chunk-1",
                "score": 0.91,
                "content": "",
                "metadata": {
                    "tenant_id": request.scope.tenant_id,
                    "doc_id": request.scope.allowed_doc_ids[0],
                    "source_chunk_id": "chunk-1",
                },
            }
        ]

    async def index_document(self, request):
        self.index_request = request
        return {
            "tenant_id": request.tenant_id,
            "doc_id": request.doc_id,
            "source_config_id": source_config_id_for_tenant(request.tenant_id),
            "article_id": article_id_for_document(request.tenant_id, request.doc_id),
            "chunk_count": len(request.chunks),
            "event_count": 0,
        }

    async def delete_document(self, tenant_id: str, doc_id: str) -> bool:
        self.deleted = (tenant_id, doc_id)
        return True


def _search_payload() -> tuple[dict[str, Any], str]:
    scope = SearchScope(
        tenant_id="tenant-a",
        user_id="user-a",
        conv_id="conv-a",
        allowed_doc_ids=["doc-a"],
    )
    return (
        {
            "query": "合同的生效日期是什么",
            "top_k": 5,
            "strategy": "multi",
            "scope": scope.model_dump(),
        },
        scope_fingerprint(scope),
    )


def test_stable_sag_identifiers_are_tenant_scoped():
    assert source_config_id_for_tenant("tenant-a") == source_config_id_for_tenant("tenant-a")
    assert source_config_id_for_tenant("tenant-a") != source_config_id_for_tenant("tenant-b")
    assert article_id_for_document("tenant-a", "doc-1") != article_id_for_document(
        "tenant-b", "doc-1"
    )
    assert sag_chunk_id("not-a-uuid") == sag_chunk_id("not-a-uuid")


def test_settings_require_mysql_and_elasticsearch(monkeypatch):
    names = [
        "DOCFLOW_MYSQL_HOST",
        "DOCFLOW_MYSQL_USER",
        "DOCFLOW_MYSQL_PASSWORD",
        "DOCFLOW_MYSQL_DATABASE",
        "SAG_ES_URL",
        "SAG_LLM_API_KEY",
        "SAG_LLM_MODEL",
        "SAG_EMBEDDING_MODEL",
        "SAG_RAG_SERVICE_TOKEN",
    ]
    for name in names:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="DOCFLOW_MYSQL_HOST"):
        SagServiceSettings.from_env()


def test_settings_bound_llm_output_for_openai_compatible_providers(monkeypatch):
    values = {
        "DOCFLOW_MYSQL_HOST": "mysql",
        "DOCFLOW_MYSQL_USER": "docflow",
        "DOCFLOW_MYSQL_PASSWORD": "secret",
        "DOCFLOW_MYSQL_DATABASE": "docflow",
        "SAG_ES_URL": "http://elasticsearch:9200",
        "SAG_LLM_API_KEY": "llm-secret",
        "SAG_LLM_MODEL": "test-model",
        "SAG_EMBEDDING_MODEL": "test-embedding",
        "SAG_RAG_SERVICE_TOKEN": "service-secret",
        "SAG_LLM_MAX_TOKENS": "4096",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    settings = SagServiceSettings.from_env()

    assert settings.llm_max_tokens == 4096
    assert settings.public_dict()["llm_max_tokens"] == 4096


def test_search_requires_bearer_and_matching_scope_fingerprint():
    runtime = _FakeRuntime()
    app = create_app(_settings(), runtime)
    payload, fingerprint = _search_payload()
    with TestClient(app) as client:
        unauthorized = client.post("/internal/v1/search", json=payload)
        assert unauthorized.status_code == 401

        mismatch = client.post(
            "/internal/v1/search",
            json=payload,
            headers={
                "Authorization": "Bearer service-secret",
                "X-DocFlow-Scope-Fingerprint": "wrong",
            },
        )
        assert mismatch.status_code == 400

        response = client.post(
            "/internal/v1/search",
            json=payload,
            headers={
                "Authorization": "Bearer service-secret",
                "X-DocFlow-Scope-Fingerprint": fingerprint,
            },
        )
        assert response.status_code == 200
        assert response.json()["results"][0]["source_chunk_id"] == "chunk-1"
        assert runtime.search_request.scope.allowed_doc_ids == ["doc-a"]
    assert runtime.started is True
    assert runtime.closed is True


def test_explicit_document_replaces_other_allowed_documents():
    scope = SearchScope(
        tenant_id="tenant-a",
        explicit_doc_id="doc-explicit",
        allowed_doc_ids=["doc-other"],
    )
    assert scope.allowed_doc_ids == ["doc-explicit"]


def test_index_and_delete_are_private_endpoints():
    runtime = _FakeRuntime()
    app = create_app(_settings(), runtime)
    headers = {"Authorization": "Bearer service-secret"}
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/index/chunks",
            headers=headers,
            json={
                "tenant_id": "tenant-a",
                "user_id": "user-a",
                "doc_id": "doc-a",
                "title": "合同",
                "file_type": "pdf",
                "chunks": [
                    {
                        "source_chunk_id": "chunk-1",
                        "content": "合同自签署之日起生效。",
                        "rank": 0,
                        "metadata": {"page_number": 2},
                    }
                ],
            },
        )
        assert response.status_code == 200
        assert response.json()["chunk_count"] == 1
        assert runtime.index_request.chunks[0].metadata["page_number"] == 2

        deleted = client.delete(
            "/internal/v1/documents/tenant-a/doc-a",
            headers=headers,
        )
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert runtime.deleted == ("tenant-a", "doc-a")


def test_readiness_reports_dependency_failure_without_leaking_secrets():
    runtime = _FakeRuntime()
    runtime.is_ready = False
    app = create_app(_settings(), runtime)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["config"]["relational_provider"] == "mysql"
    assert "password" not in str(body).lower()
    assert "secret" not in str(body).lower()
