from __future__ import annotations

import pytest

from evaluation.rag_quant_metrics import (
    aggregate_quant_results,
    answer_correctness_score,
    build_extractive_answer,
    citation_accuracy_score,
    context_precision_at_k,
    context_recall_at_k,
    evaluate_case_quant,
    fact_supported,
    faithfulness_score,
    refusal_accuracy_score,
)
from scripts.calibrate_min_score import recommend_threshold
from scripts.compare_rag_quant_reports import build_markdown
from scripts.run_rag_quant_eval import _collection_fingerprint, _validate_report_reproducibility
from scripts.run_rag_quant_eval import _rerank_by_query_overlap, _rerank_terms


def test_fact_supported_by_exact_context():
    assert fact_supported("制度适用于技术文档", ["第一条：制度适用于技术文档和合同草案。"])


def test_fact_supported_by_token_overlap():
    assert fact_supported("API_KEY_HEADER 用于认证", ["所有请求必须携带 API_KEY_HEADER 字段完成认证。"])


def test_context_recall_at_k_counts_supported_facts():
    score = context_recall_at_k(
        ["制度适用于技术文档", "召回率不低于 80%"],
        ["制度适用于技术文档和合同草案。"],
        5,
    )
    assert score == 0.5


def test_context_precision_at_k_counts_relevant_chunks():
    items = [
        {"doc_id": "doc-a", "content": "API_KEY_HEADER 用于认证。"},
        {"doc_id": "doc-b", "content": "无关天气文本。"},
    ]
    score = context_precision_at_k(
        query="API_KEY_HEADER 怎么使用",
        gold_facts=["API_KEY_HEADER 用于认证"],
        retrieved_items=items,
        expected_doc_ids=["doc-a"],
        k=2,
    )
    assert score == 0.5


def test_faithfulness_scores_unsupported_claims():
    result = faithfulness_score(
        "API_KEY_HEADER 用于认证。不存在的字段 X_AUTH 用于审批。",
        ["API_KEY_HEADER 用于认证。"],
    )
    assert result["faithfulness"] == 0.5
    assert result["unsupported_claim_count"] == 1


def test_build_extractive_answer_uses_supported_facts_only():
    answer = build_extractive_answer(
        ["召回率不低于 80%", "不存在的事实"],
        ["质量要求：召回率不低于 80%。"],
    )
    assert "召回率不低于 80%" in answer
    assert "不存在的事实" not in answer


def test_evaluate_case_quant_outputs_missing_and_noise_counts():
    result = evaluate_case_quant(
        query="召回率要求",
        retrieved_items=[
            {"doc_id": "doc-a", "content": "质量要求：召回率不低于 80%。"},
            {"doc_id": "doc-b", "content": "完全无关。"},
        ],
        gold_facts=["召回率不低于 80%", "准确率不低于 90%"],
        expected_doc_ids=["doc-a"],
        k=2,
    )
    assert result["context_recall_at_k"] == 0.5
    assert result["missing_fact_count"] == 1
    assert result["noise_chunk_count"] == 1
    assert result["top1_context_accuracy"] == 1.0
    assert result["citation_accuracy"] == 1.0


def test_aggregate_quant_results_averages_metrics():
    metrics = aggregate_quant_results([
        {
            "context_recall_at_k": 1.0,
            "context_precision_at_k": 0.5,
            "faithfulness": 1.0,
            "top1_context_accuracy": 1.0,
            "answer_correctness": 1.0,
            "citation_accuracy": 1.0,
            "refusal_accuracy": 1.0,
        },
        {
            "context_recall_at_k": 0.0,
            "context_precision_at_k": 0.5,
            "faithfulness": 0.0,
            "top1_context_accuracy": 0.0,
            "answer_correctness": 0.0,
            "citation_accuracy": 0.0,
            "refusal_accuracy": None,
        },
    ])
    assert metrics.context_recall_at_k == 0.5
    assert metrics.context_precision_at_k == 0.5
    assert metrics.faithfulness == 0.5
    assert metrics.top1_context_accuracy == 0.5
    assert metrics.answer_correctness == 0.5
    assert metrics.citation_accuracy == 0.5
    assert metrics.refusal_accuracy == 1.0
    assert metrics.refusal_case_count == 1


def test_answer_citation_and_refusal_accuracy_helpers():
    answer = "文档信息不足，需要补充订单号。"
    assert answer_correctness_score(
        answer,
        must_include=["文档信息不足"],
        must_not_include=["已完成审批"],
    ) == 1.0
    assert citation_accuracy_score(["doc-a", "doc-b"], ["doc-a", "doc-c"], k=2) == 0.5
    assert refusal_accuracy_score(answer) == 1.0


def test_compare_report_markdown_has_real_delta_columns():
    baseline = {
        "metrics": {
            "variant": "vector_only",
            "case_count": 2,
            "recall_at_5": 0.5,
            "precision_at_5": 0.2,
            "context_recall_at_5": 0.3,
            "context_precision_at_5": 0.4,
            "faithfulness": 0.8,
            "avg_latency_ms": 10.0,
            "cache_hit_rate": 0.0,
            "hit_at_1": 0.5,
            "mrr_at_5": 0.5,
            "top1_context_accuracy": 0.5,
            "answer_correctness": 0.5,
            "citation_accuracy": 0.5,
            "refusal_accuracy": 0.0,
        },
        "per_case": [],
    }
    after = {
        "metrics": {
            "variant": "hybrid",
            "case_count": 2,
            "recall_at_5": 0.75,
            "precision_at_5": 0.3,
            "context_recall_at_5": 0.5,
            "context_precision_at_5": 0.6,
            "faithfulness": 1.0,
            "avg_latency_ms": 8.0,
            "cache_hit_rate": 0.5,
            "hit_at_1": 0.75,
            "mrr_at_5": 0.75,
            "top1_context_accuracy": 0.75,
            "answer_correctness": 1.0,
            "citation_accuracy": 0.75,
            "refusal_accuracy": 1.0,
        },
        "category_metrics": {
            "by_type": {"semantic": {"case_count": 2, "recall_at_5": 0.75}},
            "by_tag": {"拒答": {"case_count": 1, "recall_at_5": 1.0}},
        },
        "per_case": [],
    }
    md = build_markdown(baseline, after)
    assert "| hybrid | 2 | 0.7500 |" in md
    assert "| recall_at_5 | +0.2500 |" in md
    assert "Category Breakdown" in md
    assert "..." not in md


def test_compare_report_can_include_extra_ablation_rows():
    baseline = {
        "metrics": {
            "variant": "vector_only",
            "case_count": 2,
            "recall_at_5": 0.5,
            "precision_at_5": 0.2,
            "context_recall_at_5": 0.3,
            "context_precision_at_5": 0.4,
            "faithfulness": 0.8,
            "avg_latency_ms": 10.0,
            "cache_hit_rate": 0.0,
        },
        "per_case": [],
    }
    lexical = {
        "metrics": {
            "variant": "lexical_only",
            "case_count": 2,
            "recall_at_5": 0.6,
            "precision_at_5": 0.25,
            "context_recall_at_5": 0.35,
            "context_precision_at_5": 0.45,
            "faithfulness": 0.8,
            "avg_latency_ms": 2.0,
            "cache_hit_rate": 0.0,
        },
        "per_case": [],
    }
    after = {
        "metrics": {
            "variant": "hybrid",
            "case_count": 2,
            "recall_at_5": 0.75,
            "precision_at_5": 0.3,
            "context_recall_at_5": 0.5,
            "context_precision_at_5": 0.6,
            "faithfulness": 1.0,
            "avg_latency_ms": 8.0,
            "cache_hit_rate": 0.5,
        },
        "per_case": [],
    }
    md = build_markdown(baseline, after, extra_reports=[lexical])
    assert "| lexical_only | 2 | 0.6000 |" in md


def test_compare_report_includes_case_level_diff_and_provenance():
    baseline = {
        "evaluation_path": "algorithm",
        "execution_class": "online_control",
        "metric_kind": "deterministic_retrieval_and_answer_proxy",
        "reproducibility": {"policy_version": "legacy", "index_version": "idx", "code_revision": "abc"},
        "metrics": {"variant": "online_control", "case_count": 1},
        "per_case": [{
            "id": "case-1", "query": "query", "retrieved_chunk_ids": ["doc:0"],
            "hit_at_1": 0.0, "recall_at_5": 0.0,
        }],
    }
    after = {
        "evaluation_path": "service",
        "execution_class": "production_candidate",
        "metric_kind": "deterministic_retrieval_and_answer_proxy",
        "reproducibility": {"policy_version": "rse00-v1", "index_version": "idx", "code_revision": "abc"},
        "metrics": {"variant": "shared_policy", "case_count": 1},
        "per_case": [{
            "id": "case-1", "query": "query", "route_mode": "hybrid",
            "retrieved_chunk_ids": ["doc:1"], "hit_at_1": 1.0, "recall_at_5": 1.0,
        }],
    }
    md = build_markdown(baseline, after)
    assert "Execution Provenance" in md
    assert "index drift: `none`" in md
    assert "Control/Treatment Case-level Diff" in md
    assert "exact Top-K match: `0/1`" in md
    assert "| case-1 | query | hybrid | doc:0 | doc:1 | +1.0000 | +1.0000 |" in md


def test_reproducibility_validation_rejects_missing_index_version():
    report = {
        "reproducibility": {
            "policy_version": "v1", "policy_config": {}, "cases_sha256": "cases",
            "code_revision": "abc", "code_fingerprint": "source", "embedding_config": "embed",
            "random_seed": 0,
        }
    }
    with pytest.raises(ValueError, match="index_version"):
        _validate_report_reproducibility(report)


def test_index_fingerprint_detects_drift_but_ignores_collection_order():
    class Collection:
        def __init__(self, rows):
            self.rows = rows

        def get(self):
            return {
                "ids": [row[0] for row in self.rows],
                "documents": [row[1] for row in self.rows],
                "metadatas": [row[2] for row in self.rows],
            }

    rows = [("b", "second", {"version": 1}), ("a", "first", {"version": 1})]
    original = _collection_fingerprint(Collection(rows))
    reordered = _collection_fingerprint(Collection(list(reversed(rows))))
    drifted = _collection_fingerprint(Collection([
        ("b", "second changed", {"version": 2}),
        ("a", "first", {"version": 1}),
    ]))
    assert original == reordered
    assert original != drifted


def test_calibrate_min_score_uses_hit_score_floor():
    report = {
        "per_case": [
            {
                "expected_doc_ids": ["doc-a"],
                "retrieved_doc_ids": ["doc-a"],
                "retrieved_scores": [0.6, 0.4],
            },
            {
                "expected_doc_ids": ["doc-b"],
                "retrieved_doc_ids": ["doc-x"],
                "retrieved_scores": [0.2],
            },
        ]
    }
    result = recommend_threshold(report)
    assert result["hit_case_count"] == 1
    assert result["miss_case_count"] == 1
    assert result["recommended_min_score"] == 0.54


def test_calibrate_min_score_uses_relevant_hit_score_not_top_noise():
    report = {
        "per_case": [
            {
                "expected_doc_ids": ["doc-a"],
                "retrieved_doc_ids": ["doc-noise", "doc-a"],
                "retrieved_scores": [1.0, 0.4],
            },
        ]
    }
    result = recommend_threshold(report)
    assert result["min_hit_score"] == 0.4
    assert result["recommended_min_score"] == 0.36


def test_rerank_terms_split_chinese_query_into_bigrams():
    terms = _rerank_terms("低于相似度阈值的检索结果")
    assert "相似" in terms
    assert "阈值" in terms
    assert "检索" in terms


def test_rerank_by_query_overlap_prefers_chinese_partial_match():
    rows = [
        {"content": "完全无关的系统说明", "score": 0.9, "_lex_score": 0.1},
        {"content": "低于阈值的结果不能直接作为强证据", "score": 0.1, "_lex_score": 0.7},
    ]
    ranked = _rerank_by_query_overlap("低于相似度阈值的检索结果能作为强证据吗", rows)
    assert ranked[0]["content"] == "低于阈值的结果不能直接作为强证据"
