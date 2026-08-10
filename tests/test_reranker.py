from __future__ import annotations

import time

import pytest

from mcp.rag_retrieval_policy import RagRetrievalPolicy, RagRetrievalPolicyConfig
from mcp.reranker import CrossEncoderReranker, CrossEncoderRerankerConfig


def _item(chunk_id: str, content: str, score: float = 0.5):
    return {
        "chunk_id": chunk_id,
        "doc_id": chunk_id.split(":", 1)[0],
        "content": content,
        "score": score,
        "raw_similarity_score": score,
        "metadata": {"doc_id": chunk_id.split(":", 1)[0], "status": "active"},
    }


def test_reranker_config_supports_shadow_rollout_and_legacy_switch(monkeypatch):
    monkeypatch.setenv("RERANKER_MODE", "shadow")
    monkeypatch.setenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")
    monkeypatch.setenv("RERANKER_MAX_CANDIDATES", "12")
    config = CrossEncoderRerankerConfig.from_env()

    assert config.mode == "shadow"
    assert config.max_candidates == 12
    assert config.to_public_dict()["model_name"] == "BAAI/bge-reranker-v2-m3"

    monkeypatch.delenv("RERANKER_MODE")
    monkeypatch.setenv("RERANKER_ENABLED", "true")
    assert CrossEncoderRerankerConfig.from_env().mode == "enforce"


def test_reranker_config_rejects_unsafe_values():
    with pytest.raises(ValueError, match="RERANKER_MODE"):
        CrossEncoderRerankerConfig(mode="unknown")
    with pytest.raises(ValueError, match="candidate limit"):
        CrossEncoderRerankerConfig(max_candidates=0)


@pytest.mark.asyncio
async def test_warmup_loads_enabled_reranker_and_can_be_disabled():
    calls = []

    def score_function(query, passages):
        calls.append((query, list(passages)))
        return [1.0]

    reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="enforce"),
        score_function=score_function,
    )
    trace = await reranker.warmup_async()

    assert trace["status"] == "ready"
    assert trace["device"] == "injected"
    assert len(calls) == 1

    disabled = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="enforce", warmup=False),
        score_function=score_function,
    )
    assert await disabled.warmup_async() == {
        "status": "skipped",
        "reason": "warmup_disabled",
    }
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_enforce_reranks_bounded_head_and_preserves_tail():
    reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(
            mode="enforce",
            max_candidates=2,
            normalize_scores=False,
        ),
        score_function=lambda _query, passages: [-2.0, 3.0] if len(passages) == 2 else [],
    )
    items = [
        _item("a:0", "first"),
        _item("b:0", "best"),
        _item("c:0", "tail"),
    ]

    result, trace = await reranker.rerank_async("which is best", items)

    assert [item["chunk_id"] for item in result] == ["b:0", "a:0", "c:0"]
    assert result[0]["rerank_score"] == 3.0
    assert result[0]["rerank_rank"] == 1
    assert "rerank_score" not in result[2]
    assert trace["status"] == "enforced"
    assert trace["scored_count"] == 2
    assert trace["changed"] is True


@pytest.mark.asyncio
async def test_shadow_records_treatment_without_changing_results():
    reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="shadow", normalize_scores=False),
        score_function=lambda _query, _passages: [0.1, 0.9],
    )
    items = [_item("a:0", "first"), _item("b:0", "best")]

    result, trace = await reranker.rerank_async("best", items)

    assert [item["chunk_id"] for item in result] == ["a:0", "b:0"]
    assert trace["status"] == "shadow"
    assert trace["treatment_chunk_ids"] == ["b:0", "a:0"]
    assert trace["scores"][0] == {"rank": 1, "chunk_id": "b:0", "rerank_score": 0.9}


@pytest.mark.asyncio
async def test_timeout_and_failure_fall_back_to_control_order():
    def slow_score(_query, passages):
        time.sleep(0.05)
        return [0.0] * len(passages)

    timeout_reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="enforce", timeout_seconds=0.005),
        score_function=slow_score,
    )
    items = [_item("a:0", "first"), _item("b:0", "second")]
    timeout_result, timeout_trace = await timeout_reranker.rerank_async("query", items)

    assert [item["chunk_id"] for item in timeout_result] == ["a:0", "b:0"]
    assert timeout_trace["status"] == "fallback"
    assert timeout_trace["reason"] == "timeout"

    def broken_score(_query, _passages):
        raise RuntimeError("model unavailable")

    broken_reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="enforce"),
        score_function=broken_score,
    )
    failed_result, failed_trace = await broken_reranker.rerank_async("query", items)

    assert [item["chunk_id"] for item in failed_result] == ["a:0", "b:0"]
    assert failed_trace["status"] == "fallback"
    assert failed_trace["failure_type"] == "RuntimeError"


@pytest.mark.asyncio
async def test_shared_policy_applies_cross_encoder_after_rule_refinements():
    async def vector_search(_query: str, _top_k: int):
        return [
            _item("noise:0", "背景介绍", 0.9),
            _item("answer:0", "目标条款：必须提供审计报告", 0.8),
        ]

    def bm25_search(_query: str, _top_k: int):
        return []

    reranker = CrossEncoderReranker(
        CrossEncoderRerankerConfig(mode="enforce", normalize_scores=False),
        score_function=lambda _query, passages: [
            10.0 if "审计报告" in passage else -10.0 for passage in passages
        ],
    )
    config = RagRetrievalPolicyConfig(
        semantic_min_final_score=0.0,
        semantic_relative_score_floor=0.0,
    )
    policy = RagRetrievalPolicy(config, cross_encoder_reranker=reranker)

    results, trace = await policy.search(
        query="目标条款需要提供什么？",
        top_k=2,
        requested_mode="semantic_only",
        vector_search=vector_search,
        bm25_search=bm25_search,
    )

    assert results[0]["chunk_id"] == "answer:0"
    assert results[0]["rerank_score"] == 10.0
    assert trace["cross_encoder_rerank"]["status"] == "enforced"
    assert trace["cross_encoder_config"]["model_name"] == "BAAI/bge-reranker-v2-m3"
    stage_names = [stage["name"] for stage in trace["stages"]]
    assert "bge_cross_encoder_rerank" in stage_names
    assert stage_names.index("bge_cross_encoder_rerank") > stage_names.index("business_rerank")
