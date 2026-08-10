from __future__ import annotations

import json

import pytest

from mcp.document_skills import DocumentSkillService
from mcp.rag_retrieval_policy import (
    RagOnlineAlignmentConfig,
    RagRetrievalPolicy,
    RagRetrievalPolicyConfig,
    normalize_item,
)
from mcp.sag_retrieval import SagRetrievalConfig, SagRetrievalError
from scripts.run_rag_quant_eval import _run_shared_policy_search


def _row(doc_id: str, chunk: int, content: str, score: float, **metadata):
    meta = {
        "doc_id": doc_id,
        "chunk_index": chunk,
        "user_id": "u1",
        "tenant_id": "t1",
        "status": "active",
        **metadata,
    }
    return {"content": content, "score": score, "metadata": meta}


class _FakeKB:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    async def search_with_scores(self, query: str, top_k: int = 5, **kwargs):
        self.calls.append((query, top_k, kwargs))
        allowed = set(kwargs.get("allowed_doc_ids") or [])
        user_id = kwargs.get("user_id")
        tenant_id = kwargs.get("tenant_id")
        rows = [
            row for row in self.rows
            if (not allowed or row["metadata"]["doc_id"] in allowed)
            and (not user_id or row["metadata"].get("user_id") == user_id)
            and (not tenant_id or row["metadata"].get("tenant_id") == tenant_id)
        ]
        return rows[:top_k]

    def search(self, query: str, top_k: int = 5, **kwargs):
        return self.rows[:top_k]


class _FakeBM25:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def search(self, query: str, top_k: int = 5):
        self.calls.append((query, top_k))
        return self.rows[:top_k]


class _FakeSag:
    def __init__(self, rows, *, mode: str, fail: bool = False):
        self.rows = rows
        self.fail = fail
        self.calls = []
        self.config = SagRetrievalConfig(
            mode=mode,
            base_url="http://sag",
            default_strategy="auto",
            fallback_to_legacy=True,
        )

    async def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise SagRetrievalError("unavailable")
        return self.rows[: kwargs["top_k"]]


def _service(*, vector_rows, lexical_rows, mode: str) -> DocumentSkillService:
    service = DocumentSkillService.__new__(DocumentSkillService)
    service._store = None
    service._kb = _FakeKB(vector_rows)
    service._bm25_index = _FakeBM25(lexical_rows)
    service._rag_alignment = RagOnlineAlignmentConfig(mode=mode)
    service._rag_policy = RagRetrievalPolicy(RagRetrievalPolicyConfig())
    return service


@pytest.mark.asyncio
async def test_enforced_online_service_matches_direct_shared_policy_top_k():
    vector_rows = [
        _row("semantic", 0, "API authentication overview", 0.9, rule_type="api"),
        _row("exact", 0, "API_KEY_HEADER usage", 0.8, rule_type="api"),
    ]
    lexical_rows = [
        _row("exact", 0, "API_KEY_HEADER usage", 8.0, rule_type="api"),
        _row("lexical", 0, "API_KEY_HEADER compatibility", 4.0, rule_type="api"),
    ]
    service = _service(vector_rows=vector_rows, lexical_rows=lexical_rows, mode="enforce")
    context = {"route_trace": {}}
    online = await service.search_handler(
        {"query": "API_KEY_HEADER 怎么使用", "top_k": 3}, context
    )

    async def vector_search(query: str, top_k: int):
        return vector_rows[:top_k]

    def bm25_search(query: str, top_k: int):
        return lexical_rows[:top_k]

    direct, _ = await service._rag_policy.search(
        query="API_KEY_HEADER 怎么使用",
        top_k=3,
        vector_search=vector_search,
        bm25_search=bm25_search,
    )
    assert [normalize_item(item)["chunk_id"] for item in online] == [
        normalize_item(item)["chunk_id"] for item in direct
    ]
    assert context["route_trace"]["rag_retrieval"]["selected_path"] == "treatment"


@pytest.mark.asyncio
async def test_shadow_returns_control_and_records_body_free_diff():
    vector_rows = [_row("vector", 0, "secret-vector-body", 0.9)]
    lexical_rows = [_row("lexical", 0, "secret-lexical-body", 9.0)]
    service = _service(vector_rows=vector_rows, lexical_rows=lexical_rows, mode="shadow")
    context = {"route_trace": {}}

    results = await service.search_handler({"query": "普通语义问题", "top_k": 1}, context)
    trace = context["route_trace"]["rag_retrieval"]

    assert len(results) == 1
    assert trace["alignment_mode"] == "shadow"
    assert trace["selected_path"] == "control"
    assert "shadow_diff" in trace
    serialized = json.dumps(trace, ensure_ascii=False)
    assert "secret-vector-body" not in serialized
    assert "secret-lexical-body" not in serialized


@pytest.mark.asyncio
async def test_disabled_mode_is_one_step_rollback_to_legacy_candidate_count():
    rows = [_row(f"doc-{index}", 0, f"body-{index}", 1.0 - (index * 0.01)) for index in range(10)]
    service = _service(vector_rows=rows, lexical_rows=rows, mode="disabled")
    context = {"route_trace": {}}

    await service.search_handler({"query": "普通语义问题", "top_k": 2}, context)

    assert service._kb.calls[0][1] == 6
    assert service._bm25_index.calls[0][1] == 6
    assert context["route_trace"]["rag_retrieval"]["selected_path"] == "control"


@pytest.mark.asyncio
async def test_disabled_mode_records_conflict_for_unique_status_query():
    rows = [
        _row("doc-1", 0, "字段 (A9): 正文状态 | 值 (B9): 生效", 1.0),
        _row("doc-1", 1, "字段 (A10): 附录状态 | 值 (B10): 暂停", 0.9),
    ]
    service = _service(vector_rows=rows, lexical_rows=rows, mode="disabled")
    context = {"route_trace": {}}

    await service.search_handler(
        {"query": "该规则当前唯一状态是什么？", "top_k": 5}, context
    )

    trace = context["route_trace"]["rag_retrieval"]
    assert trace["selected_path"] == "control"
    assert trace["answerability"] == "conflict"
    assert trace["answerability_reason"] == "contradictory_component_statuses"


@pytest.mark.asyncio
async def test_security_scope_filters_both_candidate_sources_before_rerank():
    authorized = _row("allowed", 0, "允许访问的内容", 0.2)
    unauthorized = _row("blocked", 0, "API_KEY_HEADER 高分秘密内容", 99.0)
    service = _service(
        vector_rows=[unauthorized, authorized],
        lexical_rows=[unauthorized, authorized],
        mode="enforce",
    )
    async def untrusted_vector_backend(query: str, top_k: int = 5, **kwargs):
        return [unauthorized, authorized]

    service._kb.search_with_scores = untrusted_vector_backend
    context = {
        "user_id": "u1",
        "tenant_id": "t1",
        "conv_id": "c1",
        "session_doc_ids": ["allowed"],
        "route_trace": {},
    }

    results = await service.search_handler(
        {"query": "API_KEY_HEADER 怎么使用", "top_k": 3}, context
    )

    assert {item["doc_id"] for item in results} == {"allowed"}
    trace_text = json.dumps(context["route_trace"]["rag_retrieval"])
    assert "blocked" not in trace_text


@pytest.mark.asyncio
async def test_same_user_different_tenant_isolated_before_rerank():
    tenant_one = _row("tenant-one", 0, "普通内容", 0.1)
    tenant_two = _row("tenant-two", 0, "API_KEY_HEADER 高分内容", 99.0)
    tenant_two["metadata"]["tenant_id"] = "t2"
    service = _service(
        vector_rows=[tenant_two, tenant_one],
        lexical_rows=[tenant_two, tenant_one],
        mode="enforce",
    )
    context = {"user_id": "u1", "tenant_id": "t1", "route_trace": {}}

    results = await service.search_handler(
        {"query": "API_KEY_HEADER 怎么使用", "top_k": 3}, context
    )

    assert {item["doc_id"] for item in results} == {"tenant-one"}


@pytest.mark.asyncio
async def test_offline_service_path_matches_algorithm_path():
    vector_rows = [_row("v", 0, "API overview", 0.8), _row("exact", 0, "API_KEY_HEADER", 0.7)]
    lexical_rows = [_row("exact", 0, "API_KEY_HEADER", 9.0)]

    def vector_search(query: str, top_k: int):
        return vector_rows[:top_k]

    def bm25_search(query: str, top_k: int):
        return lexical_rows[:top_k]

    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig())
    algorithm, _ = await _run_shared_policy_search(
        query="API_KEY_HEADER 怎么使用",
        top_k=2,
        vector_search=vector_search,
        bm25_search=bm25_search,
        policy=policy,
        evaluation_path="algorithm",
    )
    service, service_trace = await _run_shared_policy_search(
        query="API_KEY_HEADER 怎么使用",
        top_k=2,
        vector_search=vector_search,
        bm25_search=bm25_search,
        policy=policy,
        evaluation_path="service",
    )

    assert [item["chunk_id"] for item in algorithm] == [item["chunk_id"] for item in service]
    assert service_trace["selected_path"] == "treatment"

    repeated_rankings = []
    for _ in range(5):
        repeated, _ = await _run_shared_policy_search(
            query="API_KEY_HEADER 怎么使用",
            top_k=2,
            vector_search=vector_search,
            bm25_search=bm25_search,
            policy=policy,
            evaluation_path="service",
        )
        repeated_rankings.append([item["chunk_id"] for item in repeated])
    assert all(ranking == repeated_rankings[0] for ranking in repeated_rankings)


@pytest.mark.asyncio
async def test_sag_shadow_receives_server_scope_but_returns_legacy_control():
    legacy = _row("allowed", 0, "legacy evidence", 0.9)
    sag = _row(
        "allowed",
        0,
        "derived candidate",
        0.95,
        source_chunk_id="chunk-allowed",
        retrieval_provider="sag",
    )
    service = _service(vector_rows=[legacy], lexical_rows=[], mode="disabled")
    service._sag_retrieval = _FakeSag([sag], mode="shadow")
    context = {
        "user_id": "u1",
        "tenant_id": "t1",
        "conv_id": "c1",
        "session_doc_ids": ["allowed"],
        "route_trace": {},
    }

    result = await service.search_handler({"query": "跨文档关系", "top_k": 1}, context)

    assert result[0]["doc_id"] == "allowed"
    assert result[0]["content"] == "legacy evidence"
    assert service._sag_retrieval.calls[0]["scope"].allowed_doc_ids == ("allowed",)
    trace = context["route_trace"]["rag_retrieval"]
    assert trace["alignment_mode"] == "sag_shadow"
    assert trace["selected_path"] == "control"
    assert "derived candidate" not in json.dumps(trace, ensure_ascii=False)


@pytest.mark.asyncio
async def test_sag_enforce_failure_uses_scoped_legacy_fallback():
    allowed = _row("allowed", 0, "allowed evidence", 0.8)
    blocked = _row("blocked", 0, "blocked evidence", 0.99)
    service = _service(vector_rows=[blocked, allowed], lexical_rows=[], mode="disabled")
    service._sag_retrieval = _FakeSag([], mode="enforce", fail=True)
    context = {
        "user_id": "u1",
        "tenant_id": "t1",
        "conv_id": "c1",
        "session_doc_ids": ["allowed"],
        "route_trace": {},
    }

    result = await service.search_handler({"query": "普通语义问题", "top_k": 2}, context)

    assert {item["doc_id"] for item in result} == {"allowed"}
    trace = context["route_trace"]["rag_retrieval"]
    assert trace["alignment_mode"] == "sag_enforce"
    assert trace["sag"]["fallback"] is True
    assert trace["sag"]["error_type"] == "SagRetrievalError"
