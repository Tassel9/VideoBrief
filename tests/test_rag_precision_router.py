from __future__ import annotations

from mcp.rag_query_router import route_rag_query
from scripts.run_rag_quant_eval import (
    _business_rerank,
    _deduplicate_by_doc,
    _rerank_by_metadata,
)


def test_route_exact_code_query_to_lexical_heavy():
    route = route_rag_query("API_KEY_HEADER 怎么使用")
    assert route.intent == "exact_term"
    assert route.retrieval_mode == "lexical_heavy"
    assert "API_KEY_HEADER" in route.entities
    assert "api" in route.preferred_rule_types


def test_route_semantic_query_to_hybrid():
    route = route_rag_query("项目风险有哪些")
    assert route.intent == "semantic"
    assert route.retrieval_mode == "hybrid"


def test_route_conflict_and_refusal_are_marked_not_claimed_complete():
    conflict = route_rag_query("MEMBER10 和 NEWUSER50 叠加规则冲突怎么办")
    refusal = route_rag_query("不存在的审批状态能直接回答吗")
    assert conflict.intent == "conflict_candidate"
    assert conflict.retrieval_mode == "hybrid"
    assert refusal.intent == "refusal_candidate"


def test_route_extracts_city_and_channel_metadata_filters():
    route = route_rag_query("北京 S-BJ-001 门店的抖音订单退款渠道")
    assert route.metadata_filter["city_code"] == "BJ"
    assert route.metadata_filter["channel"] == "douyin"
    assert "city_store" in route.preferred_rule_types
    assert "channel" in route.preferred_rule_types


def test_deduplicate_by_doc_keeps_at_most_two_chunks_before_fallback():
    rows = [
        {"doc_id": "doc-a", "chunk_id": "doc-a:0"},
        {"doc_id": "doc-a", "chunk_id": "doc-a:1"},
        {"doc_id": "doc-a", "chunk_id": "doc-a:2"},
        {"doc_id": "doc-b", "chunk_id": "doc-b:0"},
    ]
    deduped = _deduplicate_by_doc(rows, top_k=3, max_per_doc=2)
    assert [row["chunk_id"] for row in deduped] == ["doc-a:0", "doc-a:1", "doc-b:0"]


def test_metadata_rerank_keeps_fallback_when_rank_gap_is_large():
    route = route_rag_query("北京门店库存怎么隔离")
    rows = [
        {
            "doc_id": "doc-api",
            "content": "通用 API 文档",
            "score": 0.9,
            "metadata": {"rule_type": "api", "city_code": "", "status": "active"},
        },
        {
            "doc_id": "doc-city",
            "content": "北京用户只能查看 BJ- 开头门店",
            "score": 0.1,
            "metadata": {"rule_type": "city_store", "city_code": "BJ", "status": "active"},
        },
    ]
    ranked = _rerank_by_metadata(route, rows)
    assert [row["doc_id"] for row in ranked] == ["doc-api", "doc-city"]
    assert ranked[1]["metadata"]["rule_type"] == "city_store"


def test_business_rerank_keeps_fallback_when_rank_gap_is_large():
    route = route_rag_query("当前退款规则 RF-2026-014")
    rows = [
        {
            "doc_id": "legacy",
            "content": "LEGACY-RF-2024-003 曾允许 24 小时退款，已失效",
            "score": 0.9,
            "metadata": {"rule_type": "refund", "status": "expired", "doc_type": "legacy_policy"},
        },
        {
            "doc_id": "active",
            "content": "RF-2026-014 规定未使用订单 30 分钟内可以退款",
            "score": 0.1,
            "metadata": {"rule_type": "refund", "status": "active", "doc_type": "policy"},
        },
    ]
    ranked = _business_rerank("当前退款规则 RF-2026-014", route, rows)
    assert [row["doc_id"] for row in ranked] == ["legacy", "active"]
    assert ranked[1]["metadata"]["status"] == "active"
