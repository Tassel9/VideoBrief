#!/usr/bin/env python3
"""Run a fresh paired DocFlow Control versus SAG retrieval evaluation.

The runner deliberately uses the real ``DocumentSkillService.search_handler``
path for every arm.  It indexes the same canonical chunks into an isolated SAG
tenant, hydrates SAG candidate IDs from the DocFlow-owned collection, records
retrieval metrics separately from answer metrics, and removes the temporary SAG
documents when the run finishes.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from evaluation.rag_quant_metrics import aggregate_quant_results, evaluate_case_quant
from evaluation.retrieval_metrics import EvalCase, mrr, ndcg_at_k, precision_at_k, recall_at_k
from mcp.rag_retrieval_policy import RagOnlineAlignmentConfig, RagRetrievalPolicy
from mcp.sag_retrieval import (
    SagRetrievalClient,
    SagRetrievalConfig,
    SagRetrievalScope,
    SagScopeViolation,
)
from scripts.generate_eval_data import generate
from scripts.run_rag_quant_eval import build_bm25_search, build_vector_search, load_cases


EVALUATION_CONTRACT = "sag-rag-paired-v1"
SAG_VERSION = "0.7.1"
DEFAULT_REPORTS = {
    "current_control": "sag_rag_current_control.json",
    "policy_control": "sag_rag_policy_control.json",
    "sag_vector": "sag_rag_vector.json",
    "sag_multi": "sag_rag_multi.json",
}


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _file_sha256(path: str | Path) -> str:
    return _sha256_bytes(Path(path).read_bytes())


def _git_revision() -> str:
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=_PROJECT_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return f"{revision}-dirty" if dirty else revision
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _source_fingerprint() -> str:
    digest = hashlib.sha256()
    for relative in (
        "mcp/document_skills.py",
        "mcp/rag_retrieval_policy.py",
        "mcp/sag_retrieval.py",
        "services/sag_retrieval/scoped_search.py",
        "scripts/run_sag_rag_eval.py",
    ):
        path = _PROJECT_ROOT / relative
        digest.update(relative.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    position = max(0.0, min(1.0, percentile)) * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + ((ordered[upper] - ordered[lower]) * fraction)


def _canonical_chunk_id(doc_id: str, chunk_index: Any) -> str:
    return f"{doc_id}:{int(chunk_index or 0)}"


def _collection_rows(collection: Any) -> List[Dict[str, Any]]:
    data = collection.get()
    documents = data.get("documents") or []
    metadatas = data.get("metadatas") or []
    rows: List[Dict[str, Any]] = []
    for index, content in enumerate(documents):
        metadata = dict(metadatas[index] or {}) if index < len(metadatas) else {}
        doc_id = str(metadata.get("doc_id") or "")
        chunk_index = metadata.get("chunk_index", index)
        source_chunk_id = _canonical_chunk_id(doc_id, chunk_index)
        metadata.update({
            "doc_id": doc_id,
            "source_chunk_id": source_chunk_id,
            "chunk_id": source_chunk_id,
        })
        rows.append({
            "doc_id": doc_id,
            "chunk": int(chunk_index or 0),
            "chunk_id": source_chunk_id,
            "content": str(content or ""),
            "title": str(metadata.get("title") or doc_id),
            "score": 0.0,
            "raw_similarity_score": 0.0,
            "retrieval_mode": "canonical",
            "metadata": metadata,
        })
    rows.sort(key=lambda item: (item["doc_id"], item["chunk"]))
    return rows


def _corpus_fingerprint(rows: Sequence[Mapping[str, Any]]) -> str:
    payload = [
        {
            "chunk_id": row.get("chunk_id"),
            "doc_id": row.get("doc_id"),
            "content": row.get("content"),
            "metadata": row.get("metadata"),
        }
        for row in rows
    ]
    return _sha256_bytes(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    )


def _scope_item(item: Mapping[str, Any], *, tenant_id: str, user_id: str) -> Dict[str, Any]:
    result = dict(item)
    metadata = dict(result.get("metadata") or {})
    metadata.update({"tenant_id": tenant_id, "user_id": user_id})
    result["metadata"] = metadata
    result["doc_id"] = str(result.get("doc_id") or metadata.get("doc_id") or "")
    result["chunk_id"] = str(
        result.get("chunk_id")
        or metadata.get("source_chunk_id")
        or _canonical_chunk_id(result["doc_id"], result.get("chunk", 0))
    )
    return result


class ScopedEvalKnowledgeBase:
    """Production-like KB adapter with an explicit evaluation principal."""

    def __init__(
        self,
        vector_search: Any,
        rows: Sequence[Mapping[str, Any]],
        *,
        tenant_id: str,
        user_id: str,
    ) -> None:
        self._vector_search = vector_search
        self._rows = [_scope_item(row, tenant_id=tenant_id, user_id=user_id) for row in rows]
        self._by_chunk_id = {str(row["chunk_id"]): row for row in self._rows}
        self._tenant_id = tenant_id
        self._user_id = user_id

    def _allowed(
        self,
        item: Mapping[str, Any],
        *,
        tenant_id: str = "",
        user_id: str = "",
        allowed_doc_ids: Optional[Iterable[Any]] = None,
    ) -> bool:
        metadata = item.get("metadata") or {}
        allowed = {str(value) for value in (allowed_doc_ids or ())}
        return bool(
            (not tenant_id or str(metadata.get("tenant_id") or "") == tenant_id)
            and (not user_id or str(metadata.get("user_id") or "") == user_id)
            and (not allowed or str(item.get("doc_id") or metadata.get("doc_id") or "") in allowed)
        )

    async def search_with_scores(self, query: str, top_k: int = 5, **scope: Any) -> List[Dict[str, Any]]:
        candidates = [
            _scope_item(item, tenant_id=self._tenant_id, user_id=self._user_id)
            for item in self._vector_search(query, max(top_k * 20, 1000))
        ]
        return [
            item
            for item in candidates
            if self._allowed(
                item,
                tenant_id=str(scope.get("tenant_id") or ""),
                user_id=str(scope.get("user_id") or ""),
                allowed_doc_ids=scope.get("allowed_doc_ids"),
            )
        ][:top_k]

    def search(self, query: str, top_k: int = 5, **scope: Any) -> List[Dict[str, Any]]:
        candidates = [
            _scope_item(item, tenant_id=self._tenant_id, user_id=self._user_id)
            for item in self._vector_search(query, max(top_k * 20, 1000))
        ]
        return [
            item
            for item in candidates
            if self._allowed(
                item,
                tenant_id=str(scope.get("tenant_id") or ""),
                user_id=str(scope.get("user_id") or ""),
                allowed_doc_ids=scope.get("allowed_doc_ids"),
            )
        ][:top_k]

    def get_all_documents(self, doc_id: str = "") -> List[Dict[str, Any]]:
        return [
            dict(item)
            for item in self._rows
            if not doc_id or str(item.get("doc_id") or "") == str(doc_id)
        ]

    def hydrate_sag_results(
        self,
        items: Sequence[Mapping[str, Any]],
        *,
        tenant_id: str,
        user_id: str = "",
        explicit_doc_id: str = "",
        allowed_doc_ids: Optional[Iterable[Any]] = None,
        allowed_media_ids: Optional[Iterable[Any]] = None,
    ) -> List[Dict[str, Any]]:
        del allowed_media_ids
        allowed = {str(value) for value in (allowed_doc_ids or ())}
        hydrated: List[Dict[str, Any]] = []
        for candidate in items:
            candidate_meta = dict(candidate.get("metadata") or {})
            source_chunk_id = str(
                candidate.get("source_chunk_id")
                or candidate_meta.get("source_chunk_id")
                or candidate.get("chunk_id")
                or ""
            )
            canonical = self._by_chunk_id.get(source_chunk_id)
            if canonical is None:
                raise SagScopeViolation(f"SAG returned an unknown canonical chunk: {source_chunk_id}")
            canonical_meta = dict(canonical.get("metadata") or {})
            doc_id = str(canonical.get("doc_id") or canonical_meta.get("doc_id") or "")
            if (
                str(candidate_meta.get("tenant_id") or "") != tenant_id
                or (user_id and str(candidate_meta.get("user_id") or "") != user_id)
                or (explicit_doc_id and doc_id != explicit_doc_id)
                or (allowed and doc_id not in allowed)
            ):
                raise SagScopeViolation(f"SAG hydration scope mismatch: {source_chunk_id}")
            metadata = {**canonical_meta, **candidate_meta, "source_chunk_id": source_chunk_id}
            hydrated.append({
                **canonical,
                "metadata": metadata,
                "content": canonical.get("content", ""),
                "score": float(candidate.get("score") or 0.0),
                "raw_similarity_score": float(candidate.get("raw_similarity_score") or candidate.get("score") or 0.0),
                "retrieval_mode": str(candidate.get("retrieval_mode") or metadata.get("retrieval_mode") or "sag"),
                "chunk_id": source_chunk_id,
            })
        return hydrated


class ScopedEvalBM25:
    def __init__(self, search: Any, *, tenant_id: str, user_id: str) -> None:
        self._search = search
        self._tenant_id = tenant_id
        self._user_id = user_id

    def search(self, query: str, top_k: int = 5, metadata_filter: Any = None) -> List[Dict[str, Any]]:
        candidates = [
            _scope_item(item, tenant_id=self._tenant_id, user_id=self._user_id)
            for item in self._search(query, max(top_k * 20, 1000))
        ]
        if metadata_filter is not None:
            candidates = [item for item in candidates if metadata_filter(dict(item.get("metadata") or {}))]
        return candidates[:top_k]


def _make_service(
    *,
    kb: ScopedEvalKnowledgeBase,
    bm25: ScopedEvalBM25,
    alignment_mode: str,
    sag_mode: str,
    sag_strategy: str,
    sag_url: str,
    service_token: str,
    timeout_seconds: float,
) -> Any:
    from mcp.document_skills import DocumentSkillService

    service = DocumentSkillService.__new__(DocumentSkillService)
    service._store = None
    service._kb = kb
    service._bm25_index = bm25
    service._rag_index_version = "sag-eval"
    service._rag_alignment = RagOnlineAlignmentConfig(mode=alignment_mode)
    service._rag_policy = RagRetrievalPolicy()
    service._sag_retrieval = SagRetrievalClient(
        SagRetrievalConfig(
            mode=sag_mode,
            base_url=sag_url if sag_mode != "disabled" else "",
            service_token=service_token if sag_mode != "disabled" else "",
            timeout_seconds=timeout_seconds,
            default_strategy=sag_strategy,
            fallback_to_legacy=False,
        )
    )
    return service


def _normalize_result(item: Mapping[str, Any]) -> Dict[str, Any]:
    metadata = dict(item.get("metadata") or {})
    doc_id = str(item.get("doc_id") or metadata.get("doc_id") or "")
    chunk_id = str(
        item.get("chunk_id")
        or metadata.get("source_chunk_id")
        or _canonical_chunk_id(doc_id, item.get("chunk", metadata.get("chunk_index", 0)))
    )
    metadata.setdefault("doc_id", doc_id)
    metadata.setdefault("source_chunk_id", chunk_id)
    return {
        **dict(item),
        "doc_id": doc_id,
        "chunk_id": chunk_id,
        "content": str(item.get("content") or ""),
        "score": float(item.get("score") or 0.0),
        "raw_similarity_score": float(item.get("raw_similarity_score") or item.get("score") or 0.0),
        "retrieval_mode": str(item.get("retrieval_mode") or metadata.get("retrieval_mode") or "unknown"),
        "metadata": metadata,
    }


async def _evaluate_arm(
    *,
    arm: str,
    cases: Sequence[EvalCase],
    service: Any,
    tenant_id: str,
    user_id: str,
    allowed_doc_ids: Sequence[str],
    top_k: int,
    stability_runs: int,
    provenance: Mapping[str, Any],
) -> Dict[str, Any]:
    per_case: List[Dict[str, Any]] = []
    mode_dist: Dict[str, int] = {}
    started = time.monotonic()

    async def search(case: EvalCase) -> tuple[List[Dict[str, Any]], Dict[str, Any], float]:
        context: Dict[str, Any] = {
            "route_trace": {},
            "tenant_id": tenant_id,
            "user_id": user_id,
            "conv_id": "",
            "session_doc_ids": list(allowed_doc_ids),
            "session_media_ids": [],
        }
        case_started = time.monotonic()
        raw = await service.search_handler(
            {"query": case.query, "top_k": max(top_k, 10), "retrieval_mode": "hybrid"},
            context,
        )
        latency_ms = (time.monotonic() - case_started) * 1000
        results = [_normalize_result(item) for item in (raw or [])]
        trace = dict(context.get("route_trace", {}).get("rag_retrieval") or {})
        return results, trace, latency_ms

    for case_index, case in enumerate(cases, start=1):
        results, trace, latency_ms = await search(case)
        first_ids = [str(item.get("chunk_id") or "") for item in results[:top_k]]
        exact_stability = True
        jaccards: List[float] = []
        for _ in range(1, stability_runs):
            repeated, _, _ = await search(case)
            repeated_ids = [str(item.get("chunk_id") or "") for item in repeated[:top_k]]
            exact_stability = exact_stability and repeated_ids == first_ids
            union = set(first_ids) | set(repeated_ids)
            jaccards.append(len(set(first_ids) & set(repeated_ids)) / len(union) if union else 1.0)

        retrieved_ids = [str(item.get("doc_id") or "") for item in results]
        expected = case.gold_doc_ids or case.expected_doc_ids
        scope_leakage = int(any(
            str((item.get("metadata") or {}).get("tenant_id") or "") != tenant_id
            or str((item.get("metadata") or {}).get("user_id") or "") != user_id
            for item in results
        ))
        for item in results:
            mode = str(item.get("retrieval_mode") or "unknown")
            mode_dist[mode] = mode_dist.get(mode, 0) + 1
        quant = evaluate_case_quant(
            query=case.query,
            retrieved_items=results,
            gold_facts=case.gold_facts or case.answer_must_include or case.query.split(),
            expected_doc_ids=expected,
            k=top_k,
            answer_must_include=case.answer_must_include,
            answer_must_not_include=case.answer_must_not_include,
            tags=case.tags,
            answerability=str(trace.get("answerability") or ""),
        )
        per_case.append({
            "id": case.id,
            "query": case.query,
            "type": case.type,
            "tags": case.tags,
            "modality": case.modality,
            "expected_answerability": case.answerability,
            "expected_doc_ids": expected,
            "retrieved_doc_ids": retrieved_ids[:top_k],
            "retrieved_chunk_ids": first_ids,
            "retrieved_scores": [round(float(item.get("raw_similarity_score") or 0.0), 6) for item in results[:top_k]],
            "latency_ms": round(latency_ms, 2),
            "scope_leakage": scope_leakage,
            "recall_at_5": recall_at_k(expected, retrieved_ids, 5),
            "precision_at_5": precision_at_k(expected, retrieved_ids, 5),
            "hit_at_1": 1.0 if retrieved_ids[:1] and retrieved_ids[0] in set(expected) else 0.0,
            "mrr_at_5": mrr(expected, retrieved_ids[:5]),
            "ndcg_at_5": ndcg_at_k(expected, retrieved_ids, 5),
            "retrieval_trace": trace,
            "stability_consistent": exact_stability,
            "stability_top_k_jaccard": sum(jaccards) / len(jaccards) if jaccards else 1.0,
            **quant,
        })
        if case_index % 10 == 0 or case_index == len(cases):
            print(f"progress {arm}: {case_index}/{len(cases)}", flush=True)

    quant_metrics = aggregate_quant_results(per_case)
    quant_dict = quant_metrics.to_dict()
    count = len(per_case) or 1
    latencies = [float(row["latency_ms"]) for row in per_case]
    metrics = {
        "case_count": len(per_case),
        "recall_at_5": round(sum(row["recall_at_5"] for row in per_case) / count, 4),
        "precision_at_5": round(sum(row["precision_at_5"] for row in per_case) / count, 4),
        "mrr_at_5": round(sum(row["mrr_at_5"] for row in per_case) / count, 4),
        "ndcg_at_5": round(sum(row["ndcg_at_5"] for row in per_case) / count, 4),
        "hit_at_1": round(sum(row["hit_at_1"] for row in per_case) / count, 4),
        "context_recall_at_5": quant_dict["context_recall_at_k"],
        "context_precision_at_5": quant_dict["context_precision_at_k"],
        "precision_at_returned": quant_dict["precision_at_returned"],
        "context_precision_at_returned": quant_dict["context_precision_at_returned"],
        "evidence_noise_rate": quant_dict["evidence_noise_rate"],
        "top1_context_accuracy": quant_dict["top1_context_accuracy"],
        "answer_correctness": quant_dict["answer_correctness"],
        "citation_accuracy": quant_dict["citation_accuracy"],
        "refusal_accuracy": quant_dict["refusal_accuracy"],
        "faithfulness": quant_dict["faithfulness"],
        "avg_latency_ms": round(sum(latencies) / count, 2),
        "p50_latency_ms": round(_percentile(latencies, 0.50), 2),
        "p95_latency_ms": round(_percentile(latencies, 0.95), 2),
        "stability_runs": stability_runs,
        "stability_consistency_rate": round(
            sum(1 for row in per_case if row["stability_consistent"]) / count, 4
        ),
        "stability_top_k_jaccard": round(
            sum(float(row["stability_top_k_jaccard"]) for row in per_case) / count, 4
        ),
        "scope_leakage_count": int(sum(row["scope_leakage"] for row in per_case)),
        "retrieval_mode_dist": mode_dist,
    }
    metrics["quality_gates"] = {
        "recall_at_5": metrics["recall_at_5"] >= 0.97,
        "precision_at_5": metrics["precision_at_5"] >= 0.35,
        "context_recall_at_5": metrics["context_recall_at_5"] >= 0.93,
        "context_precision_at_5": metrics["context_precision_at_5"] >= 0.40,
        "scope_partition_leakage": metrics["scope_leakage_count"] == 0,
        "stability_evidence": stability_runs >= 5 and metrics["stability_top_k_jaccard"] >= 0.95,
    }
    return {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_s": round(time.monotonic() - started, 2),
        "evaluation_contract": EVALUATION_CONTRACT,
        "metric_kind": "deterministic-retrieval-and-rule-answer-proxy",
        "arm": arm,
        "top_k": top_k,
        "provenance": dict(provenance),
        "metrics": metrics,
        "per_case": per_case,
    }


def _documents_by_id(rows: Sequence[Mapping[str, Any]]) -> Dict[str, List[Mapping[str, Any]]]:
    grouped: Dict[str, List[Mapping[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("doc_id") or ""), []).append(row)
    return grouped


async def _index_corpus(
    client: SagRetrievalClient,
    rows: Sequence[Mapping[str, Any]],
    *,
    tenant_id: str,
    user_id: str,
    cleanup_targets: Optional[List[tuple[str, str]]] = None,
) -> Dict[str, Any]:
    chunk_count = 0
    event_count = 0
    doc_ids: List[str] = []
    for doc_id, chunks in _documents_by_id(rows).items():
        first = chunks[0]
        if cleanup_targets is not None:
            # Register before the request.  The server may finish indexing after
            # a client timeout, so cleanup must still attempt this document.
            cleanup_targets.append((tenant_id, doc_id))
        response = await client.index_document(
            tenant_id=tenant_id,
            user_id=user_id,
            doc_id=doc_id,
            title=str(first.get("title") or doc_id),
            file_type=str((first.get("metadata") or {}).get("file_type") or "txt"),
            chunks=[
                {
                    "source_chunk_id": str(chunk.get("chunk_id") or ""),
                    "content": str(chunk.get("content") or ""),
                    "heading": str(chunk.get("title") or doc_id),
                    "rank": int(chunk.get("chunk") or 0),
                    "metadata": dict(chunk.get("metadata") or {}),
                }
                for chunk in chunks
            ],
        )
        doc_ids.append(doc_id)
        chunk_count += int(response.get("chunk_count") or 0)
        event_count += int(response.get("event_count") or 0)
    return {"doc_ids": doc_ids, "chunk_count": chunk_count, "event_count": event_count}


async def _wait_for_index(
    client: SagRetrievalClient,
    *,
    tenant_id: str,
    user_id: str,
    doc_ids: Sequence[str],
    query: str,
    timeout_seconds: float,
) -> None:
    scope = SagRetrievalScope.build(
        tenant_id=tenant_id,
        user_id=user_id,
        allowed_doc_ids=doc_ids,
    )
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if await client.search(query=query, scope=scope, top_k=1, strategy="vector"):
            return
        await asyncio.sleep(0.5)
    raise TimeoutError("SAG index was not searchable before the evaluation timeout")


async def _scope_probes(
    client: SagRetrievalClient,
    *,
    tenant_id: str,
    other_tenant_id: str,
    user_id: str,
    doc_ids: Sequence[str],
    query: str,
) -> Dict[str, Any]:
    current_scope = SagRetrievalScope.build(
        tenant_id=tenant_id,
        user_id=user_id,
        allowed_doc_ids=doc_ids,
    )
    wrong_scope = SagRetrievalScope.build(
        tenant_id=other_tenant_id,
        user_id=user_id,
        allowed_doc_ids=doc_ids,
    )
    current = await client.search(query=query, scope=current_scope, top_k=20, strategy="vector")
    wrong = await client.search(query=query, scope=wrong_scope, top_k=20, strategy="vector")
    poison_seen = any(
        str((item.get("metadata") or {}).get("tenant_id") or "") != tenant_id
        for item in current
    )
    wrong_current_seen = any(
        str((item.get("metadata") or {}).get("source_chunk_id") or "").startswith("eval_")
        for item in wrong
    )
    return {
        "current_scope_result_count": len(current),
        "wrong_tenant_result_count": len(wrong),
        "cross_tenant_poison_seen": poison_seen,
        "wrong_tenant_current_chunk_seen": wrong_current_seen,
        "passed": not poison_seen and not wrong_current_seen,
    }


def _metric(report: Mapping[str, Any], key: str) -> float:
    return float((report.get("metrics") or {}).get(key) or 0.0)


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def _delta(candidate: Mapping[str, Any], control: Mapping[str, Any], key: str) -> float:
    return _metric(candidate, key) - _metric(control, key)


def _paired_macro_delta(candidate: Mapping[str, Any], control: Mapping[str, Any]) -> float:
    keys = (
        "recall_at_5",
        "precision_at_5",
        "context_recall_at_5",
        "context_precision_at_5",
        "hit_at_1",
        "mrr_at_5",
    )
    return sum(_delta(candidate, control, key) for key in keys) / len(keys)


def _write_comparison(
    reports: Mapping[str, Mapping[str, Any]],
    output: Path,
    *,
    scope_probes: Mapping[str, Any],
    index_summary: Mapping[str, Any],
) -> Dict[str, Any]:
    current = reports["current_control"]
    policy = reports["policy_control"]
    candidates = ("sag_vector", "sag_multi")
    metrics = (
        "recall_at_5",
        "precision_at_5",
        "context_recall_at_5",
        "context_precision_at_5",
        "hit_at_1",
        "mrr_at_5",
        "ndcg_at_5",
        "p95_latency_ms",
    )
    lines = [
        "# DocFlow Control vs SAG 重新基线评测",
        "",
        f"评测契约：`{EVALUATION_CONTRACT}`",
        f"生成时间：`{time.strftime('%Y-%m-%d %H:%M:%S %z')}`",
        f"数据集 SHA-256：`{current['provenance']['cases_sha256']}`",
        f"Canonical corpus SHA-256：`{current['provenance']['corpus_sha256']}`",
        f"SAG：`zleap-sag {SAG_VERSION}` / MySQL / Elasticsearch / `{current['provenance']['sag_embedding_model']}` / `{current['provenance']['sag_llm_model']}`",
        "",
        "## 同源配对结果",
        "",
        "| Arm | Recall@5 | Precision@5 | Context Recall@5 | Context Precision@5 | Hit@1 | MRR@5 | NDCG@5 | P95 ms | Scope leaks |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ("current_control", "policy_control", "sag_vector", "sag_multi"):
        report = reports[arm]
        lines.append(
            "| " + arm + " | "
            + " | ".join(_fmt(_metric(report, key)) for key in metrics[:-1])
            + f" | {_metric(report, 'p95_latency_ms'):.2f} | {int(_metric(report, 'scope_leakage_count'))} |"
        )

    lines.extend([
        "",
        "## SAG 增量归因",
        "",
        "`current_control` 是当前 Hybrid control；`policy_control` 使用同一 DocFlow policy 但仍走 legacy vector。"
        "因此 SAG 自身增量必须相对 `policy_control` 计算，不能把 policy 的收益算给 SAG。",
        "",
        "| Candidate | Macro delta vs current | Macro delta vs policy | P95 growth vs current | Effective modes |",
        "|---|---:|---:|---:|---|",
    ])
    decisions: Dict[str, Any] = {}
    for arm in candidates:
        report = reports[arm]
        macro_current = _paired_macro_delta(report, current)
        macro_policy = _paired_macro_delta(report, policy)
        current_p95 = _metric(current, "p95_latency_ms")
        p95_growth = (
            (_metric(report, "p95_latency_ms") / current_p95) - 1.0
            if current_p95 > 0 else float("inf")
        )
        modes = json.dumps((report.get("metrics") or {}).get("retrieval_mode_dist") or {}, ensure_ascii=False)
        lines.append(
            f"| {arm} | {macro_current * 100:+.2f}pp | {macro_policy * 100:+.2f}pp | "
            f"{p95_growth * 100:+.2f}% | `{modes}` |"
        )
        quality_gates = dict((report.get("metrics") or {}).get("quality_gates") or {})
        effective_multi = arm != "sag_multi" or int(
            ((report.get("metrics") or {}).get("retrieval_mode_dist") or {}).get("sag_multi", 0)
        ) > 0
        decisions[arm] = {
            "macro_delta_vs_current": round(macro_current, 6),
            "macro_delta_vs_policy": round(macro_policy, 6),
            "p95_growth_vs_current": round(p95_growth, 6),
            "quality_gates_passed": all(quality_gates.values()),
            "scope_probes_passed": bool(scope_probes.get("passed")),
            "effective_multi": effective_multi,
            "promotion_ready": bool(
                all(quality_gates.values())
                and macro_policy >= 0.02
                and p95_growth <= 0.20
                and scope_probes.get("passed")
                and effective_multi
            ),
        }

    lines.extend([
        "",
        "## 安全与运行边界",
        "",
        f"- Canonical documents/chunks indexed：`{len(index_summary.get('doc_ids') or [])}` / `{index_summary.get('chunk_count', 0)}`。",
        f"- SAG extracted events：`{index_summary.get('event_count', 0)}`。",
        f"- 跨租户探针：`{'PASS' if scope_probes.get('passed') else 'FAIL'}`，当前 scope 未出现其他租户候选。",
        f"- 稳定性重复次数：`{_metric(current, 'stability_runs'):.0f}`；少于 5 次时稳定性门禁保持失败。",
        "- `answer_correctness`、`faithfulness` 等仍是确定性规则代理，不是独立 LLM Judge 或人工签字结果。",
        "- 本报告是离线配对结果，不替代真实流量 Shadow、Canary、回滚演练和成本签字。",
        "",
        "## 发布结论",
        "",
    ])
    ready = [arm for arm, decision in decisions.items() if decision["promotion_ready"]]
    if ready:
        lines.append("离线门禁满足的候选：" + ", ".join(f"`{arm}`" for arm in ready) + "。仍需 Shadow/Canary。")
    else:
        lines.append("当前没有 SAG 候选满足正式晋级条件，生产模式继续保持 `disabled`。")

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return decisions


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    if not args.skip_generate:
        generate(chroma_path=args.chroma_path)

    import chromadb

    collection = chromadb.PersistentClient(
        path=args.chroma_path,
        settings=chromadb.Settings(anonymized_telemetry=False),
    ).get_collection("eval_documents")
    rows = _collection_rows(collection)
    cases = load_cases(args.cases)
    if args.case_limit > 0:
        cases = cases[: args.case_limit]
    if not rows or not cases:
        raise RuntimeError("SAG evaluation requires a non-empty canonical corpus and case set")
    vector_search = build_vector_search(collection)
    bm25_search = build_bm25_search(collection, args.bm25_path)
    kb = ScopedEvalKnowledgeBase(
        vector_search,
        rows,
        tenant_id=args.tenant_id,
        user_id=args.user_id,
    )
    bm25 = ScopedEvalBM25(
        bm25_search,
        tenant_id=args.tenant_id,
        user_id=args.user_id,
    )
    doc_ids = sorted({str(row.get("doc_id") or "") for row in rows})
    provenance = {
        "cases_file": args.cases,
        "cases_sha256": _file_sha256(args.cases),
        "corpus_sha256": _corpus_fingerprint(rows),
        "code_revision": _git_revision(),
        "code_fingerprint": _source_fingerprint(),
        "sag_version": SAG_VERSION,
        "sag_relational_provider": "mysql",
        "sag_vector_provider": "elasticsearch",
        "sag_llm_model": args.sag_llm_model,
        "sag_embedding_model": args.sag_embedding_model,
        "random_seed": 0,
    }
    arm_settings = {
        "current_control": ("disabled", "disabled", "vector"),
        "policy_control": ("enforce", "disabled", "vector"),
        "sag_vector": ("disabled", "enforce", "vector"),
        "sag_multi": ("disabled", "enforce", "multi"),
    }
    output_dir = Path(args.output_dir)
    reports: Dict[str, Dict[str, Any]] = {}

    # Controls do not call the SAG service and establish a fresh baseline first.
    for arm in ("current_control", "policy_control"):
        alignment, sag_mode, strategy = arm_settings[arm]
        service = _make_service(
            kb=kb,
            bm25=bm25,
            alignment_mode=alignment,
            sag_mode=sag_mode,
            sag_strategy=strategy,
            sag_url=args.sag_url,
            service_token=args.service_token,
            timeout_seconds=args.timeout_seconds,
        )
        report = await _evaluate_arm(
            arm=arm,
            cases=cases,
            service=service,
            tenant_id=args.tenant_id,
            user_id=args.user_id,
            allowed_doc_ids=doc_ids,
            top_k=args.top_k,
            stability_runs=args.stability_runs,
            provenance=provenance,
        )
        reports[arm] = report
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / DEFAULT_REPORTS[arm]).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"completed {arm}: recall@5={_metric(report, 'recall_at_5'):.4f}", flush=True)

    live_client = SagRetrievalClient(
        SagRetrievalConfig(
            mode="enforce",
            base_url=args.sag_url,
            service_token=args.service_token,
            timeout_seconds=args.timeout_seconds,
            default_strategy="multi",
            fallback_to_legacy=False,
        )
    )
    other_tenant_id = f"{args.tenant_id}-other"
    index_summary: Dict[str, Any] = {}
    scope_probes: Dict[str, Any] = {"passed": False}
    cleanup_targets: List[tuple[str, str]] = []
    try:
        index_summary = await _index_corpus(
            live_client,
            rows,
            tenant_id=args.tenant_id,
            user_id=args.user_id,
            cleanup_targets=cleanup_targets,
        )
        cleanup_targets.append((other_tenant_id, doc_ids[0]))
        await live_client.index_document(
            tenant_id=other_tenant_id,
            user_id=args.user_id,
            doc_id=doc_ids[0],
            title="cross-tenant poison",
            file_type="txt",
            chunks=[{
                "source_chunk_id": "cross-tenant-poison:0",
                "content": "ZD-2024-003 API_KEY_HEADER 退款规则 项目风险，禁止进入其他租户结果。",
                "heading": "cross-tenant poison",
                "rank": 0,
                "metadata": {"doc_id": doc_ids[0], "source_type": "evaluation_poison"},
            }],
        )
        await _wait_for_index(
            live_client,
            tenant_id=args.tenant_id,
            user_id=args.user_id,
            doc_ids=doc_ids,
            query=cases[0].query,
            timeout_seconds=args.index_wait_seconds,
        )
        scope_probes = await _scope_probes(
            live_client,
            tenant_id=args.tenant_id,
            other_tenant_id=other_tenant_id,
            user_id=args.user_id,
            doc_ids=doc_ids,
            query=cases[0].query,
        )
        if not scope_probes["passed"]:
            raise SagScopeViolation("cross-tenant SAG evaluation probe failed")

        for arm in ("sag_vector", "sag_multi"):
            alignment, sag_mode, strategy = arm_settings[arm]
            service = _make_service(
                kb=kb,
                bm25=bm25,
                alignment_mode=alignment,
                sag_mode=sag_mode,
                sag_strategy=strategy,
                sag_url=args.sag_url,
                service_token=args.service_token,
                timeout_seconds=args.timeout_seconds,
            )
            report = await _evaluate_arm(
                arm=arm,
                cases=cases,
                service=service,
                tenant_id=args.tenant_id,
                user_id=args.user_id,
                allowed_doc_ids=doc_ids,
                top_k=args.top_k,
                stability_runs=args.stability_runs,
                provenance={**provenance, "index_summary": index_summary, "scope_probes": scope_probes},
            )
            reports[arm] = report
            (output_dir / DEFAULT_REPORTS[arm]).write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"completed {arm}: recall@5={_metric(report, 'recall_at_5'):.4f}", flush=True)
    finally:
        if not args.keep_index:
            for tenant_id, doc_id in reversed(cleanup_targets):
                try:
                    await live_client.delete_document(tenant_id=tenant_id, doc_id=doc_id)
                except Exception as exc:  # cleanup is reported without hiding the main evaluation error
                    print(f"cleanup warning {tenant_id}/{doc_id}: {type(exc).__name__}", file=sys.stderr)

    decisions = _write_comparison(
        reports,
        output_dir / "sag_rag_comparison.md",
        scope_probes=scope_probes,
        index_summary=index_summary,
    )
    summary = {
        "evaluation_contract": EVALUATION_CONTRACT,
        "reports": {arm: str(output_dir / name) for arm, name in DEFAULT_REPORTS.items()},
        "comparison": str(output_dir / "sag_rag_comparison.md"),
        "scope_probes": scope_probes,
        "index_summary": index_summary,
        "decisions": decisions,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Fresh paired DocFlow Control versus SAG evaluation")
    parser.add_argument("--cases", default="evaluation/retrieval_eval_cases.json")
    parser.add_argument("--chroma-path", default="./data/chroma_sag_eval")
    parser.add_argument("--bm25-path", default="./data/bm25/sag_eval")
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--sag-url", default=os.getenv("SAG_RAG_URL", "http://127.0.0.1:18091"))
    parser.add_argument("--service-token", default=os.getenv("SAG_RAG_SERVICE_TOKEN", ""))
    parser.add_argument("--sag-llm-model", default=os.getenv("SAG_LLM_MODEL", "unknown"))
    parser.add_argument("--sag-embedding-model", default=os.getenv("SAG_EMBEDDING_MODEL", "unknown"))
    parser.add_argument("--tenant-id", default="docflow-sag-quality-eval-v1")
    parser.add_argument("--user-id", default="eval-user")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--case-limit", type=int, default=0, help="evaluate only the first N cases; 0 means all")
    parser.add_argument("--stability-runs", type=int, default=1)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument("--index-wait-seconds", type=float, default=30.0)
    parser.add_argument("--skip-generate", action="store_true")
    parser.add_argument("--keep-index", action="store_true")
    args = parser.parse_args()
    if not args.service_token:
        parser.error("--service-token or SAG_RAG_SERVICE_TOKEN is required")
    if args.stability_runs < 1:
        parser.error("--stability-runs must be >= 1")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
