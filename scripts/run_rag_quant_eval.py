#!/usr/bin/env python3
"""
Run DocFlow RAG quant evaluation.

Examples:
    python scripts/run_rag_quant_eval.py --variant vector_only --output reports/rag_quant_baseline.json
    python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank --output reports/rag_quant_after.json
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    import chromadb
except ModuleNotFoundError:
    chromadb = None  # type: ignore[assignment]

from evaluation.rag_quant_metrics import aggregate_quant_results, evaluate_case_quant, tokenize
from evaluation.retrieval_metrics import (
    EvalCase,
    mrr,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)
from mcp.bm25_index import BM25Index
from mcp.hybrid_retriever import HybridRetriever
from mcp.rag_query_router import RagQueryRoute, route_rag_query
from mcp.rag_retrieval_policy import (
    RagOnlineAlignmentConfig,
    RagRetrievalPolicy,
    RagRetrievalPolicyConfig,
)
from scripts.generate_eval_data import generate


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


SUPPORTED_VARIANTS = {
    "vector_only",
    "online_control",
    "semantic_only",
    "lexical_only",
    "hybrid",
    "hybrid_rewrite_rerank",
    "hybrid_rewrite_rerank_cache",
    "hybrid_dynamic_router",
    "hybrid_dynamic_router_dedup",
    "hybrid_dynamic_router_dedup_metadata",
    "hybrid_dynamic_router_dedup_metadata_rerank",
    "shared_policy",
}

_DYNAMIC_VARIANTS = {
    "hybrid_dynamic_router",
    "hybrid_dynamic_router_dedup",
    "hybrid_dynamic_router_dedup_metadata",
    "hybrid_dynamic_router_dedup_metadata_rerank",
    "shared_policy",
}

SUPPORTED_EVALUATION_PATHS = {"algorithm", "service"}


def load_cases(cases_path: str) -> List[EvalCase]:
    with open(cases_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [EvalCase.from_dict(item) for item in data.get("cases", [])]


def _distance_to_similarity(distance: Any) -> float:
    try:
        dist = float(distance)
    except (TypeError, ValueError):
        return 0.0
    if dist <= 0:
        return 1.0
    return round(1.0 / (1.0 + dist), 4)


def _open_eval_collection(chroma_path: str):
    if chromadb is None:
        raise RuntimeError("chromadb is required to open the RAG evaluation collection")
    client = chromadb.PersistentClient(
        path=chroma_path,
        settings=chromadb.Settings(anonymized_telemetry=False),
    )
    return client.get_or_create_collection(name="eval_documents")


def _normalize_item(item: Dict[str, Any]) -> Dict[str, Any]:
    metadata = dict(item.get("metadata") or {})
    doc_id = item.get("doc_id") or metadata.get("doc_id") or ""
    chunk = item.get("chunk", metadata.get("chunk_index", 0))
    return {
        "doc_id": doc_id,
        "chunk": chunk,
        "chunk_id": f"{doc_id}:{chunk}",
        "title": item.get("title") or metadata.get("title", ""),
        "content": item.get("content", ""),
        "score": item.get("score", 0.0),
        "raw_similarity_score": item.get("raw_similarity_score", item.get("score", 0.0)),
        "retrieval_mode": item.get("retrieval_mode", "vector"),
        "_lex_score": item.get("_lex_score", 0.0),
        "_sem_score": item.get("_sem_score", 0.0),
        "metadata": metadata,
    }


def build_vector_search(collection) -> Callable[[str, int], List[Dict[str, Any]]]:
    def search(query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        doc_count = max(int(collection.count() or 0), 1)
        results = collection.query(query_texts=[query], n_results=min(top_k, doc_count))
        items: List[Dict[str, Any]] = []
        if results["documents"] and results["documents"][0]:
            for doc, meta, dist in zip(
                results["documents"][0],
                results["metadatas"][0],
                results["distances"][0],
            ):
                meta = meta or {}
                score = _distance_to_similarity(dist)
                items.append(_normalize_item({
                    "doc_id": meta.get("doc_id", ""),
                    "title": meta.get("title", ""),
                    "content": doc,
                    "score": score,
                    "raw_similarity_score": score,
                    "chunk": meta.get("chunk_index", 0),
                    "metadata": meta,
                    "retrieval_mode": "vector",
                }))
        return items

    return search


def build_bm25_search(collection, index_path: str) -> Callable[[str, int], List[Dict[str, Any]]]:
    data = collection.get()
    documents = []
    for doc, meta in zip(data.get("documents") or [], data.get("metadatas") or []):
        documents.append({"content": doc, "metadata": meta or {}})

    index = BM25Index(index_path)
    index.build(documents)

    def search(query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        return [_normalize_item(item) for item in index.search(query, top_k=top_k)]

    return search


def _rerank_terms(query: str) -> List[str]:
    terms: List[str] = []
    for token in tokenize(query):
        if len(token) < 2:
            continue
        terms.append(token)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", token):
            terms.extend(token[i:i + 2] for i in range(len(token) - 1))
    return list(dict.fromkeys(terms))


def _rerank_by_query_overlap(query: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    query_tokens = _rerank_terms(query)
    if not query_tokens:
        return items

    def score(item: Dict[str, Any]) -> Tuple[float, float, float]:
        content = str(item.get("content") or "").lower()
        hits = sum(1 for token in query_tokens if token.lower() in content)
        overlap = hits / len(query_tokens)
        lex_score = float(item.get("_lex_score") or 0.0)
        return (overlap, lex_score, float(item.get("score") or 0.0))

    return sorted(items, key=score, reverse=True)


def _doc_key(item: Dict[str, Any]) -> str:
    return str(item.get("doc_id") or item.get("metadata", {}).get("doc_id") or "")


def _deduplicate_by_doc(items: List[Dict[str, Any]], *, top_k: int, max_per_doc: int = 2) -> List[Dict[str, Any]]:
    """Limit adjacent chunks from one document while preserving ranked fallback."""
    selected: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    for item in items:
        key = _doc_key(item)
        if counts.get(key, 0) >= max_per_doc:
            continue
        selected.append(item)
        counts[key] = counts.get(key, 0) + 1
        if len(selected) >= top_k:
            break
    if len(selected) < top_k:
        selected_ids = {id(item) for item in selected}
        for item in items:
            if id(item) in selected_ids:
                continue
            selected.append(item)
            if len(selected) >= top_k:
                break
    return selected[:top_k]


def _metadata_text(item: Dict[str, Any]) -> str:
    metadata = item.get("metadata") or {}
    parts = [
        item.get("title", ""),
        item.get("content", ""),
        metadata.get("doc_type", ""),
        metadata.get("rule_type", ""),
        metadata.get("city_code", ""),
        metadata.get("merchant_id", ""),
        metadata.get("voucher_id", ""),
        metadata.get("status", ""),
        metadata.get("channel", ""),
        metadata.get("entity", ""),
    ]
    return " ".join(str(part) for part in parts if part is not None).lower()


def _metadata_match_score(route: RagQueryRoute, item: Dict[str, Any]) -> float:
    metadata = item.get("metadata") or {}
    text = _metadata_text(item)
    score = 0.0

    for key, expected in route.metadata_filter.items():
        value = str(metadata.get(key, "")).lower()
        expected_l = str(expected).lower()
        if not expected_l:
            continue
        if key == "status":
            if expected_l == "expired" and "expired" in value:
                score += 0.8
            elif expected_l == "active" and "expired" in value:
                score -= 0.8
            continue
        if expected_l in value:
            score += 0.8

    for rule_type in route.preferred_rule_types:
        if rule_type.lower() in text:
            score += 0.6

    for entity in route.entities:
        if entity.lower() in text:
            score += 0.8

    return score


def _rerank_by_metadata(route: RagQueryRoute, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Promote metadata-compatible chunks without dropping fallback evidence."""
    def score(pair: Tuple[int, Dict[str, Any]]) -> Tuple[float, float, float]:
        index, item = pair
        rank_score = 1.0 / (index + 1)
        return (
            rank_score + (0.15 * _metadata_match_score(route, item)),
            float(item.get("_lex_score") or 0.0),
            float(item.get("score") or 0.0),
        )

    return [item for _, item in sorted(enumerate(items), key=score, reverse=True)]


def _business_rerank(query: str, route: RagQueryRoute, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Business-aware rerank: exact/entity/status match plus noise penalties."""
    query_terms = _rerank_terms(query)

    def score(pair: Tuple[int, Dict[str, Any]]) -> Tuple[float, float, float]:
        index, item = pair
        metadata = item.get("metadata") or {}
        text = _metadata_text(item)
        term_hits = sum(1 for term in query_terms if term.lower() in text)
        term_score = term_hits / len(query_terms) if query_terms else 0.0
        metadata_score = _metadata_match_score(route, item)
        base = float(item.get("score") or 0.0)
        lex = float(item.get("_lex_score") or 0.0)

        doc_type = str(metadata.get("doc_type", "")).lower()
        status = str(metadata.get("status", "")).lower()
        penalty = 0.0
        if route.metadata_filter.get("status") == "active" and "expired" in status:
            penalty += 0.08
        if route.intent == "exact_term" and doc_type in {"project_doc"} and "project" not in route.preferred_rule_types:
            penalty += 0.08
        if route.intent == "exact_term" and doc_type in {"media_policy"} and "media" not in route.preferred_rule_types:
            penalty += 0.05

        rank_score = 1.0 / (index + 1)
        total = rank_score + (0.05 * metadata_score) + (0.05 * term_score) + (0.02 * lex) + (0.01 * base) - penalty
        return (total, metadata_score, base)

    return [item for _, item in sorted(enumerate(items), key=score, reverse=True)]


def _merge_ranked_items(*groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge ranked result groups by chunk id/content while preserving order."""
    merged: List[Dict[str, Any]] = []
    seen = set()
    for group in groups:
        for item in group:
            norm = _normalize_item(item)
            key = norm.get("chunk_id") or f"{norm.get('doc_id')}:{hash(norm.get('content', '')[:120])}"
            if key in seen:
                continue
            seen.add(key)
            merged.append(norm)
    return merged


class _EvalKnowledgeBaseAdapter:
    """Expose the production service contract over the frozen eval collection."""

    def __init__(
        self,
        vector_search: Callable[[str, int], List[Dict[str, Any]]],
        all_documents: Sequence[Dict[str, Any]] = (),
    ):
        self._vector_search = vector_search
        self._all_documents = list(all_documents)

    async def search_with_scores(self, query: str, top_k: int = 5, **scope: Any) -> List[Dict[str, Any]]:
        candidates = self._vector_search(query, max(top_k * 20, 1000))
        tenant_id = str(scope.get("tenant_id") or "")
        user_id = str(scope.get("user_id") or "")
        allowed_doc_ids = {str(value) for value in scope.get("allowed_doc_ids") or []}
        return [
            item for item in candidates
            if (not tenant_id or str((item.get("metadata") or {}).get("tenant_id") or "") == tenant_id)
            and (not user_id or str((item.get("metadata") or {}).get("user_id") or "") == user_id)
            and (not allowed_doc_ids or str(item.get("doc_id") or "") in allowed_doc_ids)
        ][:top_k]

    def search(self, query: str, top_k: int = 5, **_: Any) -> List[Dict[str, Any]]:
        return self._vector_search(query, top_k)

    def get_all_documents(self, doc_id: str = "") -> List[Dict[str, Any]]:
        if not doc_id:
            return [dict(item) for item in self._all_documents]
        return [
            dict(item) for item in self._all_documents
            if str(item.get("doc_id") or (item.get("metadata") or {}).get("doc_id") or "") == str(doc_id)
        ]


class _EvalBM25Adapter:
    def __init__(self, bm25_search: Callable[[str, int], List[Dict[str, Any]]]):
        self._bm25_search = bm25_search

    def search(
        self,
        query: str,
        top_k: int = 5,
        metadata_filter: Callable[[Dict[str, Any]], bool] | None = None,
    ) -> List[Dict[str, Any]]:
        candidates = self._bm25_search(query, max(top_k * 20, 1000))
        if metadata_filter is not None:
            candidates = [
                item for item in candidates if metadata_filter(dict(item.get("metadata") or {}))
            ]
        return candidates[:top_k]


def _file_sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _git_revision() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(_PROJECT_ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        revision = completed.stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(_PROJECT_ROOT),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return f"{revision}-dirty" if dirty else revision
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _source_fingerprint() -> str:
    digest = hashlib.sha256()
    for relative_path in (
        "core/evo_reranker.py",
        "mcp/reranker.py",
        "mcp/rag_retrieval_policy.py",
        "mcp/document_skills.py",
        "scripts/run_rag_quant_eval.py",
    ):
        path = _PROJECT_ROOT / relative_path
        digest.update(relative_path.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _validate_report_reproducibility(report: Dict[str, Any]) -> None:
    reproducibility = report.get("reproducibility") or {}
    required = (
        "policy_version",
        "policy_config",
        "cases_sha256",
        "index_version",
        "code_revision",
        "code_fingerprint",
        "embedding_config",
        "cross_encoder_config",
        "cross_encoder_config_hash",
        "evo_config",
        "evo_config_hash",
        "random_seed",
    )
    missing = [key for key in required if key not in reproducibility]
    if missing:
        raise ValueError(f"RAG evaluation report missing reproducibility fields: {missing}")


def _collection_fingerprint(collection: Any) -> str:
    data = collection.get()
    rows = []
    ids = data.get("ids") or []
    documents = data.get("documents") or []
    metadatas = data.get("metadatas") or []
    for index, item_id in enumerate(ids):
        rows.append({
            "id": item_id,
            "document": documents[index] if index < len(documents) else "",
            "metadata": metadatas[index] if index < len(metadatas) else {},
        })
    rows.sort(key=lambda item: str(item["id"]))
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _collection_documents(collection: Any) -> List[Dict[str, Any]]:
    data = collection.get()
    documents = data.get("documents") or []
    metadatas = data.get("metadatas") or []
    ids = data.get("ids") or []
    rows: List[Dict[str, Any]] = []
    for index, content in enumerate(documents):
        metadata = dict(metadatas[index] or {}) if index < len(metadatas) else {}
        rows.append(_normalize_item({
            "chunk_id": str(ids[index]) if index < len(ids) else "",
            "doc_id": str(metadata.get("doc_id") or ""),
            "chunk": metadata.get("chunk_index", index),
            "title": metadata.get("title", ""),
            "content": content,
            "metadata": metadata,
            "score": 0.0,
            "raw_similarity_score": 0.0,
            "retrieval_mode": "context_hydration",
        }))
    return rows


async def _run_shared_policy_search(
    *,
    query: str,
    top_k: int,
    vector_search: Callable[[str, int], List[Dict[str, Any]]],
    bm25_search: Callable[[str, int], List[Dict[str, Any]]],
    policy: RagRetrievalPolicy,
    evaluation_path: str,
    tenant_id: str = "",
    all_documents: Sequence[Dict[str, Any]] = (),
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if evaluation_path == "service":
        from mcp.document_skills import DocumentSkillService

        service = DocumentSkillService.__new__(DocumentSkillService)
        service._store = None
        service._kb = _EvalKnowledgeBaseAdapter(vector_search, all_documents)
        service._bm25_index = _EvalBM25Adapter(bm25_search)
        service._rag_alignment = RagOnlineAlignmentConfig(mode="enforce")
        service._rag_policy = policy
        context: Dict[str, Any] = {
            "route_trace": {},
            "tenant_id": tenant_id,
            "user_id": "" if tenant_id else "",
            "conv_id": "",
        }
        results = await service.search_handler(
            {"query": query, "top_k": top_k, "retrieval_mode": "hybrid"},
            context,
        )
        return [_normalize_item(item) for item in results], dict(
            context["route_trace"].get("rag_retrieval") or {}
        )

    async def async_vector(q: str, k: int) -> List[Dict[str, Any]]:
        return vector_search(q, k)

    async def evo_context_loader(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        candidate_docs = {
            str(item.get("doc_id") or (item.get("metadata") or {}).get("doc_id") or "")
            for item in candidates
        }
        return [
            dict(item) for item in all_documents
            if str(item.get("doc_id") or (item.get("metadata") or {}).get("doc_id") or "") in candidate_docs
            and (
                not tenant_id
                or str((item.get("metadata") or {}).get("tenant_id") or "") == tenant_id
            )
        ]

    return await policy.search(
        query=query,
        top_k=top_k,
        vector_search=async_vector,
        bm25_search=bm25_search,
        requested_mode="hybrid",
        evo_context_loader=evo_context_loader,
    )


def _aggregate_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {}
    n = len(rows)
    fields = [
        "recall_at_5",
        "precision_at_5",
        "precision_at_returned",
        "context_recall_at_k",
        "context_precision_at_k",
        "context_precision_at_returned",
        "evidence_noise_rate",
        "fact_recall",
        "scope_leakage",
        "hit_at_1",
        "mrr_at_5",
        "top1_context_accuracy",
        "answer_correctness",
        "citation_accuracy",
    ]
    result = {"case_count": n}
    for field in fields:
        result[field] = round(sum(float(row.get(field, 0.0)) for row in rows) / n, 4)
    refusal_rows = [row for row in rows if row.get("refusal_accuracy") is not None]
    result["refusal_case_count"] = len(refusal_rows)
    result["refusal_accuracy"] = (
        round(sum(float(row.get("refusal_accuracy", 0.0)) for row in refusal_rows) / len(refusal_rows), 4)
        if refusal_rows else 0.0
    )
    return result


def _category_breakdown(per_case: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_type: Dict[str, List[Dict[str, Any]]] = {}
    by_tag: Dict[str, List[Dict[str, Any]]] = {}
    by_modality: Dict[str, List[Dict[str, Any]]] = {}
    by_answerability: Dict[str, List[Dict[str, Any]]] = {}
    for row in per_case:
        by_type.setdefault(str(row.get("type") or "unknown"), []).append(row)
        by_modality.setdefault(str(row.get("modality") or "unknown"), []).append(row)
        by_answerability.setdefault(str(row.get("expected_answerability") or "unknown"), []).append(row)
        for tag in row.get("tags") or []:
            by_tag.setdefault(str(tag), []).append(row)
    return {
        "by_type": {key: _aggregate_rows(rows) for key, rows in sorted(by_type.items())},
        "by_tag": {key: _aggregate_rows(rows) for key, rows in sorted(by_tag.items())},
        "by_modality": {key: _aggregate_rows(rows) for key, rows in sorted(by_modality.items())},
        "by_answerability": {
            key: _aggregate_rows(rows) for key, rows in sorted(by_answerability.items())
        },
    }


async def _run_search(
    *,
    query: str,
    top_k: int,
    variant: str,
    vector_search: Callable[[str, int], List[Dict[str, Any]]],
    bm25_search: Callable[[str, int], List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    async def async_vector(q: str, k: int) -> List[Dict[str, Any]]:
        return vector_search(q, k)

    if variant in {"vector_only", "semantic_only"}:
        return vector_search(query, top_k)
    if variant == "lexical_only":
        return bm25_search(query, top_k)
    if variant == "online_control":
        retriever = HybridRetriever(
            vector_search=async_vector,
            bm25_search=bm25_search,
            mode="hybrid",
        )
        results = await retriever.search(
            query, top_k=max(top_k * 3, top_k), mode="hybrid"
        )
        return [_normalize_item(item) for item in results[:top_k]]

    if variant in _DYNAMIC_VARIANTS:
        route = route_rag_query(query)
        candidate_k = max(top_k * 4, top_k)
        if route.retrieval_mode == "lexical_heavy":
            lexical = bm25_search(query, candidate_k)
            semantic = vector_search(query, max(top_k, candidate_k // 2))
            normalized = _merge_ranked_items(lexical, semantic)
        else:
            retriever = HybridRetriever(
                vector_search=async_vector,
                bm25_search=bm25_search,
                mode="hybrid",
            )
            results = await retriever.search(query, top_k=candidate_k, mode="hybrid")
            normalized = [_normalize_item(item) for item in results]

        for item in normalized:
            item["route_intent"] = route.intent
            item["route_mode"] = route.retrieval_mode
            item["metadata_filter"] = dict(route.metadata_filter)

        normalized = _rerank_by_query_overlap(query, normalized) if route.use_rerank else normalized
        if variant in {"hybrid_dynamic_router_dedup_metadata", "hybrid_dynamic_router_dedup_metadata_rerank"}:
            normalized = _rerank_by_metadata(route, normalized)
        if variant == "hybrid_dynamic_router_dedup_metadata_rerank":
            normalized = _business_rerank(query, route, normalized)
        if variant in {
            "hybrid_dynamic_router_dedup",
            "hybrid_dynamic_router_dedup_metadata",
            "hybrid_dynamic_router_dedup_metadata_rerank",
        }:
            normalized = _deduplicate_by_doc(normalized, top_k=top_k, max_per_doc=2)
        return normalized[:top_k]

    retriever = HybridRetriever(
        vector_search=async_vector,
        bm25_search=bm25_search,
        mode="hybrid",
    )
    candidate_k = top_k if variant == "hybrid" else max(top_k * 3, top_k)
    results = await retriever.search(query, top_k=candidate_k, mode="hybrid")
    normalized = [_normalize_item(item) for item in results]
    if variant in {"hybrid_rewrite_rerank", "hybrid_rewrite_rerank_cache"}:
        normalized = _rerank_by_query_overlap(query, normalized)
    return normalized[:top_k]


async def run_eval(
    *,
    cases_path: str,
    chroma_path: str,
    bm25_path: str,
    variant: str,
    output_path: str,
    top_k: int = 5,
    skip_generate: bool = False,
    evaluation_path: str = "algorithm",
    stability_runs: int = 1,
) -> Dict[str, Any]:
    if variant not in SUPPORTED_VARIANTS:
        raise ValueError(f"unsupported variant: {variant}")
    if evaluation_path not in SUPPORTED_EVALUATION_PATHS:
        raise ValueError(f"unsupported evaluation path: {evaluation_path}")
    if evaluation_path == "service" and variant != "shared_policy":
        raise ValueError("service evaluation path requires variant=shared_policy")
    if stability_runs < 1:
        raise ValueError("stability_runs must be >= 1")
    if not skip_generate:
        generate(chroma_path=chroma_path)

    cases = load_cases(cases_path)
    collection = _open_eval_collection(chroma_path)
    vector_search = build_vector_search(collection)
    bm25_search = build_bm25_search(collection, bm25_path)
    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig.from_env())
    index_version = _collection_fingerprint(collection)
    all_documents = _collection_documents(collection)

    cache: Dict[Tuple[str, ...], Tuple[List[Dict[str, Any]], Dict[str, Any]]] = {}
    cache_requests = 0
    cache_hits = 0
    per_case: List[Dict[str, Any]] = []
    recall_sums = {1: 0.0, 3: 0.0, 5: 0.0, 10: 0.0}
    precision_sums = {1: 0.0, 3: 0.0, 5: 0.0, 10: 0.0}
    mrr_sum = 0.0
    ndcg_sum = 0.0
    mode_dist: Dict[str, int] = {}

    started = time.monotonic()
    use_cache = variant.endswith("_cache")

    async def search_with_optional_cache(
        query: str, k: int, *, tenant_id: str = ""
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        nonlocal cache_requests, cache_hits
        key = (
            variant,
            evaluation_path,
            policy.config.config_hash(),
            policy.cross_encoder_reranker.config.config_hash(),
            policy.evo_reranker.config.config_hash(),
            index_version,
            tenant_id,
            query,
            str(k),
        )
        cache_requests += 1
        if use_cache and key in cache:
            cache_hits += 1
            return cache[key]
        if variant == "shared_policy":
            results, retrieval_trace = await _run_shared_policy_search(
                query=query,
                top_k=k,
                vector_search=vector_search,
                bm25_search=bm25_search,
                policy=policy,
                evaluation_path=evaluation_path,
                tenant_id=tenant_id,
                all_documents=all_documents,
            )
        else:
            results = await _run_search(
                query=query,
                top_k=k,
                variant=variant,
                vector_search=vector_search,
                bm25_search=bm25_search,
            )
            retrieval_trace = {}
        payload = (results, retrieval_trace)
        if use_cache:
            cache[key] = payload
        return payload

    for case in cases:
        case_started = time.monotonic()
        results, retrieval_trace = await search_with_optional_cache(
            case.query, max(top_k, 10), tenant_id=case.tenant_id
        )
        if use_cache:
            results, retrieval_trace = await search_with_optional_cache(
                case.query, max(top_k, 10), tenant_id=case.tenant_id
            )
        latency_ms = (time.monotonic() - case_started) * 1000
        first_chunk_ids = [str(item.get("chunk_id") or "") for item in results[:top_k]]
        stability_consistent = True
        stability_jaccards: List[float] = []
        for _ in range(1, stability_runs):
            repeated, _ = await search_with_optional_cache(
                case.query, max(top_k, 10), tenant_id=case.tenant_id
            )
            repeated_ids = [str(item.get("chunk_id") or "") for item in repeated[:top_k]]
            if repeated_ids != first_chunk_ids:
                stability_consistent = False
            union = set(first_chunk_ids) | set(repeated_ids)
            overlap = set(first_chunk_ids) & set(repeated_ids)
            stability_jaccards.append(len(overlap) / len(union) if union else 1.0)

        retrieved_ids = [str(item.get("doc_id") or "") for item in results]
        scope_leakage = float(any(
            case.tenant_id
            and str((item.get("metadata") or {}).get("tenant_id") or "") != case.tenant_id
            for item in results
        ))
        expected = case.gold_doc_ids or case.expected_doc_ids
        for k in recall_sums:
            recall_sums[k] += recall_at_k(expected, retrieved_ids, k)
            precision_sums[k] += precision_at_k(expected, retrieved_ids, k)
        mrr_sum += mrr(expected, retrieved_ids)
        ndcg_sum += ndcg_at_k(expected, retrieved_ids, 5)
        for item in results:
            mode = str(item.get("retrieval_mode") or "unknown")
            mode_dist[mode] = mode_dist.get(mode, 0) + 1

        gold_facts = case.gold_facts or case.answer_must_include or case.query.split()
        quant = evaluate_case_quant(
            query=case.query,
            retrieved_items=results,
            gold_facts=gold_facts,
            expected_doc_ids=expected,
            k=top_k,
            answer_must_include=case.answer_must_include,
            answer_must_not_include=case.answer_must_not_include,
            tags=case.tags,
            answerability=str(retrieval_trace.get("answerability") or ""),
        )
        route = route_rag_query(case.query) if variant in _DYNAMIC_VARIANTS else None
        per_case.append({
            "id": case.id,
            "query": case.query,
            "type": case.type,
            "tags": case.tags,
            "modality": case.modality,
            "tenant_id": case.tenant_id,
            "split": case.split,
            "expected_answerability": case.answerability,
            "scope_leakage": scope_leakage,
            "expected_doc_ids": expected,
            "retrieved_doc_ids": retrieved_ids[:top_k],
            "retrieved_chunk_ids": [str(item.get("chunk_id") or "") for item in results[:top_k]],
            "retrieved_scores": [round(float(item.get("raw_similarity_score") or item.get("score") or 0.0), 4) for item in results[:top_k]],
            "latency_ms": round(latency_ms, 2),
            "recall_at_5": recall_at_k(expected, retrieved_ids, 5),
            "precision_at_5": precision_at_k(expected, retrieved_ids, 5),
            "legacy_precision_at_5": precision_at_k(expected, retrieved_ids, 5),
            "hit_at_1": 1.0 if retrieved_ids[:1] and retrieved_ids[0] in set(expected) else 0.0,
            "mrr_at_5": mrr(expected, retrieved_ids[:5]),
            "route_intent": route.intent if route else "",
            "route_mode": route.retrieval_mode if route else "",
            "metadata_filter": dict(route.metadata_filter) if route else {},
            "retrieval_trace": retrieval_trace,
            "stability_consistent": stability_consistent,
            "stability_top_k_jaccard": (
                sum(stability_jaccards) / len(stability_jaccards) if stability_jaccards else 1.0
            ),
            **quant,
        })

    elapsed_s = time.monotonic() - started
    n = len(cases) or 1
    quant_metrics = aggregate_quant_results(per_case)
    metrics = {
        "variant": variant,
        "case_count": len(cases),
        "recall_at_1": round(recall_sums[1] / n, 4),
        "recall_at_3": round(recall_sums[3] / n, 4),
        "recall_at_5": round(recall_sums[5] / n, 4),
        "recall_at_10": round(recall_sums[10] / n, 4),
        "precision_at_1": round(precision_sums[1] / n, 4),
        "precision_at_3": round(precision_sums[3] / n, 4),
        "precision_at_5": round(precision_sums[5] / n, 4),
        "legacy_precision_at_5": round(precision_sums[5] / n, 4),
        "precision_at_returned": quant_metrics.to_dict()["precision_at_returned"],
        "precision_at_10": round(precision_sums[10] / n, 4),
        "mrr": round(mrr_sum / n, 4),
        "mrr_at_5": round(sum(float(row.get("mrr_at_5", 0.0)) for row in per_case) / n, 4),
        "ndcg_at_5": round(ndcg_sum / n, 4),
        "context_recall_at_5": quant_metrics.to_dict()["context_recall_at_k"],
        "context_precision_at_5": quant_metrics.to_dict()["context_precision_at_k"],
        "context_precision_at_returned": quant_metrics.to_dict()["context_precision_at_returned"],
        "evidence_noise_rate": quant_metrics.to_dict()["evidence_noise_rate"],
        "fact_recall": quant_metrics.to_dict()["fact_recall"],
        "hit_at_1": round(sum(float(row.get("hit_at_1", 0.0)) for row in per_case) / n, 4),
        "top1_context_accuracy": quant_metrics.to_dict()["top1_context_accuracy"],
        "answer_correctness": quant_metrics.to_dict()["answer_correctness"],
        "citation_accuracy": quant_metrics.to_dict()["citation_accuracy"],
        "refusal_accuracy": quant_metrics.to_dict()["refusal_accuracy"],
        "refusal_case_count": quant_metrics.refusal_case_count,
        "faithfulness": quant_metrics.to_dict()["faithfulness"],
        "unsupported_claim_count": quant_metrics.unsupported_claim_count,
        "unsupported_claim_rate": quant_metrics.to_dict()["unsupported_claim_rate"],
        "missing_fact_count": quant_metrics.missing_fact_count,
        "noise_chunk_count": quant_metrics.noise_chunk_count,
        "avg_latency_ms": round(sum(row["latency_ms"] for row in per_case) / n, 2),
        "cache_hit_rate": round(cache_hits / cache_requests, 4) if cache_requests else 0.0,
        "retrieval_mode_dist": mode_dist,
        "stability_runs": stability_runs,
        "stability_consistency_rate": round(
            sum(1 for row in per_case if row.get("stability_consistent")) / n, 4
        ),
        "stability_top_k_jaccard": round(
            sum(float(row.get("stability_top_k_jaccard", 1.0)) for row in per_case) / n, 4
        ),
        "scope_leakage_count": int(sum(float(row.get("scope_leakage", 0.0)) for row in per_case)),
    }
    metrics["release_gates"] = {
        "recall_at_5": metrics["recall_at_5"] >= 0.97,
        "context_recall_at_5": metrics["context_recall_at_5"] >= 0.93,
        "hit_at_1": metrics["hit_at_1"] >= 0.85,
        "mrr_at_5": metrics["mrr_at_5"] >= 0.90,
        "precision_at_returned": metrics["precision_at_returned"] >= 0.60,
        "context_precision_at_returned": metrics["context_precision_at_returned"] >= 0.60,
        "evidence_noise_rate": metrics["evidence_noise_rate"] <= 0.40,
        "refusal_accuracy": metrics["refusal_accuracy"] >= 0.90,
        "stability_top_k_jaccard": metrics["stability_top_k_jaccard"] >= 0.95,
        "scope_partition_leakage": metrics["scope_leakage_count"] == 0,
    }
    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": round(elapsed_s, 2),
        "cases_file": cases_path,
        "chroma_path": chroma_path,
        "bm25_path": bm25_path,
        "variant": variant,
        "evaluation_path": evaluation_path,
        "execution_class": "production_candidate" if variant == "shared_policy" else (
            "online_control" if variant == "online_control" else "historical_only"
        ),
        "metric_kind": "rag-eval-v2",
        "evaluation_contract": "rag-eval-v2",
        "top_k": top_k,
        "reproducibility": {
            "policy_version": policy.config.policy_version if variant == "shared_policy" else "legacy",
            "policy_config": policy.config.to_dict() if variant == "shared_policy" else {},
            "policy_config_hash": policy.config.config_hash() if variant == "shared_policy" else "legacy",
            "cross_encoder_config": (
                policy.cross_encoder_reranker.config.to_public_dict()
                if variant == "shared_policy" else {}
            ),
            "cross_encoder_config_hash": (
                policy.cross_encoder_reranker.config.config_hash()
                if variant == "shared_policy" else "legacy"
            ),
            "evo_config": policy.evo_reranker.config.to_public_dict() if variant == "shared_policy" else {},
            "evo_config_hash": policy.evo_reranker.config.config_hash() if variant == "shared_policy" else "legacy",
            "cases_sha256": _file_sha256(cases_path),
            "index_version": index_version,
            "code_revision": _git_revision(),
            "code_fingerprint": _source_fingerprint(),
            "embedding_config": "chroma_eval_default_embedding",
            "random_seed": 0,
        },
        "metrics": metrics,
        "category_metrics": _category_breakdown(per_case),
        "per_case": per_case,
    }

    _validate_report_reproducibility(report)

    if output_path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("RAG quant report saved: %s", out)

    _print_summary(report)
    return report


def _print_summary(report: Dict[str, Any]) -> None:
    m = report["metrics"]
    print("\n" + "=" * 72)
    print("  DocFlow RAG quant evaluation")
    print("=" * 72)
    print(f"  variant:       {report['variant']}")
    print(f"  path:          {report.get('evaluation_path', 'algorithm')}")
    print(f"  cases:         {m['case_count']}")
    print(f"  elapsed:       {report['elapsed_s']}s")
    print(f"  recall@5:      {m['recall_at_5']:.4f}")
    print(f"  precision@5:   {m['precision_at_5']:.4f}")
    print(f"  hit@1:         {m['hit_at_1']:.4f}")
    print(f"  mrr@5:         {m['mrr_at_5']:.4f}")
    print(f"  context_r@5:   {m['context_recall_at_5']:.4f}")
    print(f"  context_p@5:   {m['context_precision_at_5']:.4f}")
    print(f"  top1 ctx acc:  {m['top1_context_accuracy']:.4f}")
    print(f"  answer corr:   {m['answer_correctness']:.4f}")
    print(f"  citation acc:  {m['citation_accuracy']:.4f}")
    print(f"  refusal acc:   {m['refusal_accuracy']:.4f}")
    print(f"  faithfulness:  {m['faithfulness']:.4f}")
    print(f"  avg latency:   {m['avg_latency_ms']:.2f}ms")
    print(f"  cache hit:     {m['cache_hit_rate']:.4f}")
    print("=" * 72 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="DocFlow RAG quant evaluation")
    parser.add_argument("--cases", default="evaluation/retrieval_eval_cases.json")
    parser.add_argument("--chroma-path", default="./data/chroma_eval")
    parser.add_argument("--bm25-path", default="./data/bm25/eval_documents")
    parser.add_argument("--variant", default="hybrid_rewrite_rerank", choices=sorted(SUPPORTED_VARIANTS))
    parser.add_argument(
        "--evaluation-path",
        default="algorithm",
        choices=sorted(SUPPORTED_EVALUATION_PATHS),
        help="algorithm calls retrieval functions directly; service calls DocumentSkillService.search_handler",
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--stability-runs",
        type=int,
        default=1,
        help="repeat each deterministic query and report exact Top-K consistency",
    )
    parser.add_argument("--output", default="reports/rag_quant_after.json")
    parser.add_argument("--skip-generate", action="store_true")
    args = parser.parse_args()

    asyncio.run(run_eval(
        cases_path=args.cases,
        chroma_path=args.chroma_path,
        bm25_path=args.bm25_path,
        variant=args.variant,
        output_path=args.output,
        top_k=args.top_k,
        skip_generate=args.skip_generate,
        evaluation_path=args.evaluation_path,
        stability_runs=args.stability_runs,
    ))


if __name__ == "__main__":
    main()
