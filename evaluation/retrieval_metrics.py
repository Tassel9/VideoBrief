"""
检索质量度量 — Recall@K, Precision@K, MRR, NDCG 指标计算。

用于 Phase 0 基线评测和后续各 Phase 的回归验证。
不依赖外部服务，可离线运行。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class EvalCase:
    """单条评测 case 定义。"""
    id: str
    query: str
    type: str                          # exact_term | semantic | cross_doc; sub-scenarios live in tags
    expected_doc_ids: List[str]        # 期望命中的 doc_id 列表
    expected_chunk_indices: List[int] = field(default_factory=list)
    gold_doc_ids: List[str] = field(default_factory=list)
    gold_chunk_ids: List[str] = field(default_factory=list)
    gold_facts: List[str] = field(default_factory=list)
    answer_must_include: List[str] = field(default_factory=list)
    answer_must_not_include: List[str] = field(default_factory=list)
    min_recall_at_3: Optional[float] = None
    min_recall_at_5: Optional[float] = None
    tags: List[str] = field(default_factory=list)
    modality: str = "unknown"
    tenant_id: str = ""
    answerability: str = "sufficient"
    split: str = "legacy"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalCase":
        expected_doc_ids = data.get("expected_doc_ids") or data.get("gold_doc_ids", [])
        return cls(
            id=data["id"],
            query=data["query"],
            type=data.get("type", "semantic"),
            expected_doc_ids=expected_doc_ids,
            expected_chunk_indices=data.get("expected_chunk_indices", []),
            gold_doc_ids=data.get("gold_doc_ids", expected_doc_ids),
            gold_chunk_ids=data.get("gold_chunk_ids", []),
            gold_facts=data.get("gold_facts", []),
            answer_must_include=data.get("answer_must_include", []),
            answer_must_not_include=data.get("answer_must_not_include", []),
            min_recall_at_3=data.get("min_recall_at_3"),
            min_recall_at_5=data.get("min_recall_at_5"),
            tags=data.get("tags", []),
            modality=str(data.get("modality") or data.get("format") or "unknown"),
            tenant_id=str(data.get("tenant_id") or ""),
            answerability=str(data.get("answerability") or "sufficient"),
            split=str(data.get("split") or "legacy"),
        )


@dataclass
class RetrievalMetrics:
    """单次评测的检索指标。"""
    recall_at_1: float = 0.0
    recall_at_3: float = 0.0
    recall_at_5: float = 0.0
    precision_at_1: float = 0.0
    precision_at_3: float = 0.0
    precision_at_5: float = 0.0
    mrr: float = 0.0
    ndcg_at_5: float = 0.0
    query_count: int = 0
    avg_latency_ms: float = 0.0
    retrieval_mode_dist: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "recall_at_1": round(self.recall_at_1, 4),
            "recall_at_3": round(self.recall_at_3, 4),
            "recall_at_5": round(self.recall_at_5, 4),
            "precision_at_1": round(self.precision_at_1, 4),
            "precision_at_3": round(self.precision_at_3, 4),
            "precision_at_5": round(self.precision_at_5, 4),
            "mrr": round(self.mrr, 4),
            "ndcg_at_5": round(self.ndcg_at_5, 4),
            "query_count": self.query_count,
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "retrieval_mode_dist": self.retrieval_mode_dist,
        }


def recall_at_k(expected_ids: List[str], retrieved_ids: List[str], k: int) -> float:
    """Recall@K：期望文档中有多少出现在检索结果的前 K 个中。"""
    if not expected_ids:
        return 0.0
    top_k = set(retrieved_ids[:k])
    hits = sum(1 for eid in expected_ids if eid in top_k)
    return hits / len(expected_ids)


def precision_at_k(expected_ids: List[str], retrieved_ids: List[str], k: int) -> float:
    """Precision@K：检索结果的前 K 个中有多少是相关的。"""
    if k == 0 or not retrieved_ids:
        return 0.0
    expected_set = set(expected_ids)
    top_k = retrieved_ids[:k]
    hits = sum(1 for rid in top_k if rid in expected_set)
    return hits / k


def mrr(expected_ids: List[str], retrieved_ids: List[str]) -> float:
    """Mean Reciprocal Rank：第一个相关结果的排名的倒数。"""
    if not expected_ids:
        return 0.0
    for rank, rid in enumerate(retrieved_ids, start=1):
        if rid in expected_ids:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(expected_ids: List[str], retrieved_ids: List[str], k: int) -> float:
    """
    Normalized Discounted Cumulative Gain @ K。

    简化版：相关 = 1（在期望集合中），不相关 = 0（不在）。
    """
    if not expected_ids or k == 0:
        return 0.0

    expected_set = set(expected_ids)

    # DCG
    dcg = 0.0
    for i, rid in enumerate(retrieved_ids[:k], start=1):
        relevance = 1 if rid in expected_set else 0
        dcg += relevance / math.log2(i + 1)

    # IDCG（ideal：所有期望文档排在最前面）
    idcg = 0.0
    ideal_relevances = sorted([1] * min(len(expected_ids), k) + [0] * max(0, k - len(expected_ids)), reverse=True)
    for i, rel in enumerate(ideal_relevances[:k], start=1):
        idcg += rel / math.log2(i + 1)

    return dcg / idcg if idcg > 0 else 0.0


def compute_metrics(
    cases: List[EvalCase],
    search_fn,
    k_values: tuple = (1, 3, 5),
) -> RetrievalMetrics:
    """
    批量运行评测 case 并聚合指标。

    Args:
        cases: 评测 case 列表
        search_fn: 检索函数 (query: str, top_k: int) -> List[Dict[str, Any]]
        k_values: 计算 Recall@K / Precision@K 的 K 值

    Returns:
        RetrievalMetrics: 聚合后的指标
    """
    import time

    if not cases:
        return RetrievalMetrics()

    recall_sums = {k: 0.0 for k in k_values}
    precision_sums = {k: 0.0 for k in k_values}
    mrr_sum = 0.0
    ndcg_sum = 0.0
    total_latency = 0.0
    mode_dist: Dict[str, int] = {}

    for case in cases:
        t0 = time.monotonic()
        results = search_fn(case.query, top_k=max(k_values))
        latency = (time.monotonic() - t0) * 1000
        total_latency += latency

        # 提取检索到的 doc_id 列表
        retrieved_ids = [r.get("doc_id", "") or "" for r in results]

        for k in k_values:
            recall_sums[k] += recall_at_k(case.expected_doc_ids, retrieved_ids, k)
            precision_sums[k] += precision_at_k(case.expected_doc_ids, retrieved_ids, k)

        mrr_sum += mrr(case.expected_doc_ids, retrieved_ids)
        ndcg_sum += ndcg_at_k(case.expected_doc_ids, retrieved_ids, 5)

        # 统计 retrieval_mode 分布
        for r in results:
            mode = r.get("retrieval_mode", "vector")
            mode_dist[mode] = mode_dist.get(mode, 0) + 1

    n = len(cases)
    metrics = RetrievalMetrics(query_count=n, avg_latency_ms=total_latency / n)
    for k in k_values:
        setattr(metrics, f"recall_at_{k}", recall_sums[k] / n)
        setattr(metrics, f"precision_at_{k}", precision_sums[k] / n)
    metrics.mrr = mrr_sum / n
    metrics.ndcg_at_5 = ndcg_sum / n
    metrics.retrieval_mode_dist = mode_dist

    return metrics
