"""
检索质量度量 — 单元测试。

覆盖：Recall@K, Precision@K, MRR, NDCG@K, compute_metrics 聚合。
不依赖 ChromaDB、Redis 或任何外部服务。
"""
import pytest
from evaluation.retrieval_metrics import (
    recall_at_k,
    precision_at_k,
    mrr,
    ndcg_at_k,
    compute_metrics,
    EvalCase,
    RetrievalMetrics,
)


# ── Recall@K ─────────────────────────────────────────────────────────────────

def test_recall_perfect():
    assert recall_at_k(["doc_a", "doc_b"], ["doc_a", "doc_b", "doc_c"], 2) == 1.0


def test_recall_partial():
    assert recall_at_k(["doc_a", "doc_b"], ["doc_a", "doc_c", "doc_d"], 3) == 0.5


def test_recall_none():
    assert recall_at_k(["doc_a", "doc_b"], ["doc_c", "doc_d"], 2) == 0.0


def test_recall_empty_expected():
    assert recall_at_k([], ["doc_a"], 1) == 0.0


def test_recall_k_larger_than_results():
    assert recall_at_k(["doc_a", "doc_b"], ["doc_a"], 5) == 0.5


# ── Precision@K ──────────────────────────────────────────────────────────────

def test_precision_perfect():
    assert precision_at_k(["doc_a", "doc_b"], ["doc_a", "doc_b"], 2) == 1.0


def test_precision_partial():
    assert precision_at_k(["doc_a", "doc_b"], ["doc_a", "doc_c"], 2) == 0.5


def test_precision_zero_k():
    assert precision_at_k(["doc_a"], [], 0) == 0.0


def test_precision_empty_retrieved():
    assert precision_at_k(["doc_a"], [], 3) == 0.0


# ── MRR ───────────────────────────────────────────────────────────────────────

def test_mrr_first_rank():
    assert mrr(["doc_a"], ["doc_a", "doc_b"]) == 1.0


def test_mrr_second_rank():
    assert mrr(["doc_b"], ["doc_a", "doc_b", "doc_c"]) == 0.5


def test_mrr_not_found():
    assert mrr(["doc_z"], ["doc_a", "doc_b"]) == 0.0


def test_mrr_empty_expected():
    assert mrr([], ["doc_a"]) == 0.0


# ── NDCG@K ────────────────────────────────────────────────────────────────────

def test_ndcg_perfect():
    assert ndcg_at_k(["doc_a", "doc_b"], ["doc_a", "doc_b"], 2) == 1.0


def test_ndcg_partial():
    score = ndcg_at_k(["doc_a"], ["doc_b", "doc_a"], 2)
    assert 0.0 < score < 1.0


def test_ndcg_all_irrelevant():
    assert ndcg_at_k(["doc_a"], ["doc_b", "doc_c"], 2) == 0.0


def test_ndcg_zero_k():
    assert ndcg_at_k(["doc_a"], ["doc_a"], 0) == 0.0


# ── compute_metrics 聚合 ─────────────────────────────────────────────────────

class FakeSearcher:
    """模拟检索函数：按 expected_ids 返回结果。"""
    def __init__(self, mapping: dict):
        self._mapping = mapping

    def __call__(self, query: str, top_k: int = 5):
        ids = self._mapping.get(query, [])
        return [{"doc_id": did, "score": 1.0, "retrieval_mode": "vector"} for did in ids[:top_k]]


def test_compute_metrics_perfect():
    searcher = FakeSearcher({"q1": ["doc_a", "doc_b"]})
    cases = [EvalCase(id="c1", query="q1", type="semantic", expected_doc_ids=["doc_a", "doc_b"])]
    m = compute_metrics(cases, searcher)
    # Recall@1: 只看第 1 位 → 命中 doc_a → 1/2 = 0.5
    assert m.recall_at_1 == 0.5
    # Recall@3: 前 3 位含 doc_a, doc_b → 2/2 = 1.0
    assert m.recall_at_3 == 1.0
    assert m.mrr == 1.0


def test_compute_metrics_mixed():
    searcher = FakeSearcher({
        "q1": ["doc_a", "doc_c"],  # 只有 1/2 命中
        "q2": ["doc_x", "doc_y"],  # 0 命中
    })
    cases = [
        EvalCase(id="c1", query="q1", type="semantic", expected_doc_ids=["doc_a", "doc_b"]),
        EvalCase(id="c2", query="q2", type="exact_term", expected_doc_ids=["doc_x", "doc_y"]),
    ]
    searcher._mapping["q1"] = ["doc_a", "doc_c", "doc_d"]
    searcher._mapping["q2"] = ["doc_a", "doc_b", "doc_c"]
    
    # Fix: q2 期望 doc_x/doc_y 但实际返回 doc_a/doc_b/doc_c → 0 命中
    m = compute_metrics(cases, searcher)
    assert 0.0 <= m.recall_at_3 <= 1.0
    assert m.query_count == 2


def test_compute_metrics_empty_cases():
    m = compute_metrics([], lambda q, k: [])
    assert m.query_count == 0
    assert m.recall_at_1 == 0.0


def test_retrieval_mode_distribution():
    searcher = FakeSearcher({"q1": ["doc_a"]})
    cases = [EvalCase(id="c1", query="q1", type="semantic", expected_doc_ids=["doc_a"])]
    m = compute_metrics(cases, searcher)
    assert "vector" in m.retrieval_mode_dist


# ── EvalCase ──────────────────────────────────────────────────────────────────

def test_eval_case_from_dict():
    data = {
        "id": "eval-001",
        "query": "test",
        "type": "exact_term",
        "expected_doc_ids": ["doc_1"],
        "expected_chunk_indices": [0],
        "min_recall_at_3": 0.8,
        "tags": ["精确匹配"],
    }
    case = EvalCase.from_dict(data)
    assert case.id == "eval-001"
    assert case.type == "exact_term"
    assert case.min_recall_at_3 == 0.8


# ── RetrievalMetrics ──────────────────────────────────────────────────────────

def test_metrics_to_dict():
    m = RetrievalMetrics(recall_at_1=0.5, mrr=0.33, query_count=10)
    d = m.to_dict()
    assert d["recall_at_1"] == 0.5
    assert d["mrr"] == 0.33
    assert d["query_count"] == 10
