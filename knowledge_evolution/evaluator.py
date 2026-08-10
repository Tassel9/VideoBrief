"""Paired offline evaluation for Document-only versus Document+Wiki."""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Mapping, Sequence

from evaluation.retrieval_metrics import mrr, ndcg_at_k, precision_at_k, recall_at_k
from knowledge_evolution.models import KnowledgeEvalCase, canonical_hash, new_id, utc_now
from knowledge_evolution.store import KnowledgeEvolutionStore


SearchFn = Callable[[str, int], list[dict[str, Any]]]


class LexicalCorpusRetriever:
    """Small deterministic corpus retriever used by the offline demo runner."""

    def __init__(self, documents: Sequence[Mapping[str, Any]]):
        self.documents = [dict(item) for item in documents]

    @staticmethod
    def _terms(text: str) -> set[str]:
        return KnowledgeEvolutionStore._search_terms(text)

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        query_terms = self._terms(query)
        scored: list[dict[str, Any]] = []
        for document in self.documents:
            text = f"{document.get('title', '')}\n{document.get('text', '')}"
            doc_terms = self._terms(text)
            score = len(query_terms & doc_terms) / max(1, len(query_terms))
            if score <= 0:
                continue
            scored.append(
                {
                    "doc_id": str(document["doc_id"]),
                    "title": str(document.get("title") or ""),
                    "content": str(document.get("text") or ""),
                    "score": round(score, 6),
                    "retrieval_mode": "document_lexical",
                    "source_refs": list(document.get("source_refs") or []),
                    "tenant_id": str(document.get("tenant_id") or ""),
                }
            )
        scored.sort(key=lambda item: (-float(item["score"]), str(item["doc_id"])))
        return scored[: max(1, int(top_k))]


class DocumentWikiRetriever:
    """Fuse a baseline document retriever with the separately indexed Wiki."""

    def __init__(
        self,
        baseline: LexicalCorpusRetriever,
        store: KnowledgeEvolutionStore,
        *,
        tenant_id: str,
        scope_type: str | None = None,
        scope_id: str | None = None,
    ):
        self.baseline = baseline
        self.store = store
        self.tenant_id = tenant_id
        self.scope_type = scope_type
        self.scope_id = scope_id

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        wiki = self.store.search_wiki(
            query,
            tenant_id=self.tenant_id,
            scope_type=self.scope_type,
            scope_id=self.scope_id,
            top_k=top_k,
        )
        for item in wiki:
            item["tenant_id"] = self.tenant_id
        documents = self.baseline.search(query, top_k=top_k)
        combined: dict[str, dict[str, Any]] = {}
        for item in [*wiki, *documents]:
            doc_id = str(item.get("doc_id") or "")
            previous = combined.get(doc_id)
            if previous is None or float(item.get("score") or 0.0) > float(previous.get("score") or 0.0):
                combined[doc_id] = item
        ranked = sorted(combined.values(), key=lambda item: (-float(item.get("score") or 0.0), str(item["doc_id"])))
        return ranked[: max(1, int(top_k))]


class PairedKnowledgeEvaluator:
    """Run both arms on the same cases and persist the promotion decision."""

    CONTRACT = "knowledge-wiki-paired-v1"

    def __init__(self, store: KnowledgeEvolutionStore | None = None):
        self.store = store

    def run(
        self,
        *,
        tenant_id: str,
        candidate_id: str,
        candidate_revision: int,
        cases: Sequence[KnowledgeEvalCase],
        baseline_search: SearchFn,
        candidate_search: SearchFn,
        top_k: int = 5,
        min_recall_delta: float = 0.0,
        precision_tolerance: float = 0.05,
        min_citation_accuracy: float = 0.95,
    ) -> dict[str, Any]:
        if not cases:
            raise ValueError("paired knowledge evaluation requires at least one case")
        baseline_rows: list[tuple[KnowledgeEvalCase, list[dict[str, Any]], float]] = []
        candidate_rows: list[tuple[KnowledgeEvalCase, list[dict[str, Any]], float]] = []
        case_results: list[dict[str, Any]] = []

        for case in cases:
            t0 = time.perf_counter()
            baseline = baseline_search(case.query, top_k)
            baseline_ms = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            candidate = candidate_search(case.query, top_k)
            candidate_ms = (time.perf_counter() - t1) * 1000
            baseline_rows.append((case, baseline, baseline_ms))
            candidate_rows.append((case, candidate, candidate_ms))
            expected = list(case.expected_ids)
            baseline_ids = [str(item.get("doc_id") or "") for item in baseline]
            candidate_ids = [str(item.get("doc_id") or "") for item in candidate]
            case_results.append(
                {
                    "id": case.id,
                    "query": case.query,
                    "expected_ids": expected,
                    "baseline_ids": baseline_ids,
                    "candidate_ids": candidate_ids,
                    "baseline_recall_at_k": round(recall_at_k(expected, baseline_ids, top_k), 4),
                    "candidate_recall_at_k": round(recall_at_k(expected, candidate_ids, top_k), 4),
                    "baseline_latency_ms": round(baseline_ms, 3),
                    "candidate_latency_ms": round(candidate_ms, 3),
                }
            )

        baseline_metrics = self._aggregate(baseline_rows, tenant_id=tenant_id, top_k=top_k)
        candidate_metrics = self._aggregate(candidate_rows, tenant_id=tenant_id, top_k=top_k)
        citation_accuracy = self._citation_accuracy(candidate_rows)
        candidate_metrics["citation_accuracy"] = round(citation_accuracy, 4)
        baseline_metrics["citation_accuracy"] = round(self._citation_accuracy(baseline_rows), 4)
        delta = {
            "recall_at_k": round(candidate_metrics["recall_at_k"] - baseline_metrics["recall_at_k"], 4),
            "precision_at_k": round(candidate_metrics["precision_at_k"] - baseline_metrics["precision_at_k"], 4),
            "mrr": round(candidate_metrics["mrr"] - baseline_metrics["mrr"], 4),
            "ndcg_at_k": round(candidate_metrics["ndcg_at_k"] - baseline_metrics["ndcg_at_k"], 4),
            "p95_latency_ms": round(candidate_metrics["p95_latency_ms"] - baseline_metrics["p95_latency_ms"], 3),
        }
        reasons: list[str] = []
        if delta["recall_at_k"] < min_recall_delta:
            reasons.append("recall_regression")
        if delta["precision_at_k"] < -abs(precision_tolerance):
            reasons.append("precision_regression")
        if citation_accuracy < min_citation_accuracy:
            reasons.append("citation_accuracy")
        if int(candidate_metrics["scope_leakage_count"]) > 0:
            reasons.append("scope_leakage")
        report = {
            "evaluation_id": new_id("knowledge_eval"),
            "tenant_id": tenant_id,
            "candidate_id": candidate_id,
            "candidate_revision": int(candidate_revision),
            "evaluation_contract": self.CONTRACT,
            "dataset_hash": canonical_hash(
                [
                    {"id": case.id, "query": case.query, "expected_ids": list(case.expected_ids)}
                    for case in cases
                ]
            ),
            "top_k": int(top_k),
            "baseline": baseline_metrics,
            "candidate": candidate_metrics,
            "delta": delta,
            "case_results": case_results,
            "decision": "keep_staged" if not reasons else "rollback",
            "reason_codes": reasons,
            "created_at": utc_now(),
        }
        if self.store is not None:
            self.store.record_evaluation(report)
        return report

    @staticmethod
    def _aggregate(
        rows: Sequence[tuple[KnowledgeEvalCase, list[dict[str, Any]], float]],
        *,
        tenant_id: str,
        top_k: int,
    ) -> dict[str, Any]:
        recalls: list[float] = []
        precisions: list[float] = []
        reciprocal_ranks: list[float] = []
        ndcgs: list[float] = []
        latencies: list[float] = []
        scope_leaks = 0
        for case, results, latency in rows:
            ids = [str(item.get("doc_id") or "") for item in results]
            expected = list(case.expected_ids)
            recalls.append(recall_at_k(expected, ids, top_k))
            precisions.append(precision_at_k(expected, ids, top_k))
            reciprocal_ranks.append(mrr(expected, ids))
            ndcgs.append(ndcg_at_k(expected, ids, top_k))
            latencies.append(latency)
            scope_leaks += sum(
                1
                for item in results
                if str(item.get("tenant_id") or "") != tenant_id
            )
        return {
            "case_count": len(rows),
            "recall_at_k": round(sum(recalls) / len(rows), 4),
            "precision_at_k": round(sum(precisions) / len(rows), 4),
            "mrr": round(sum(reciprocal_ranks) / len(rows), 4),
            "ndcg_at_k": round(sum(ndcgs) / len(rows), 4),
            "p95_latency_ms": round(PairedKnowledgeEvaluator._percentile(latencies, 0.95), 3),
            "scope_leakage_count": scope_leaks,
        }

    @staticmethod
    def _citation_accuracy(
        rows: Sequence[tuple[KnowledgeEvalCase, list[dict[str, Any]], float]],
    ) -> float:
        relevant = 0
        cited = 0
        for case, results, _latency in rows:
            expected = set(case.expected_ids)
            for item in results:
                if str(item.get("doc_id") or "") not in expected:
                    continue
                relevant += 1
                if item.get("source_refs"):
                    cited += 1
        return cited / relevant if relevant else 0.0

    @staticmethod
    def _percentile(values: Sequence[float], quantile: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(float(value) for value in values)
        index = max(0, min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1))
        return ordered[index]
