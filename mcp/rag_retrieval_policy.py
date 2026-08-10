"""Versioned, deterministic retrieval policy shared by online RAG and evaluation.

The policy deliberately starts after security scoping.  Callers must push tenant,
session and document constraints into both lexical and semantic callbacks before
passing candidates here; reranking is therefore unable to reintroduce data that
was filtered by the authorization boundary.
"""
from __future__ import annotations

import hashlib
import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.evo_reranker import EvoDocumentReranker, should_rerank_document
from mcp.hybrid_retriever import HybridRetriever
from mcp.rag_query_router import RagQueryRoute, route_rag_query
from mcp.reranker import CrossEncoderReranker


logger = logging.getLogger(__name__)


VectorSearch = Callable[[str, int], Awaitable[List[Dict[str, Any]]]]
LexicalSearch = Callable[[str, int], List[Dict[str, Any]]]
EvoContextLoader = Callable[[List[Dict[str, Any]]], Awaitable[List[Dict[str, Any]]]]

POLICY_VERSION = "rse00-v2"
ALIGNMENT_MODES = {"disabled", "shadow", "enforce"}
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]*|[\u4e00-\u9fff]+|\d+(?:\.\d+)?")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class RagRetrievalPolicyConfig:
    """Immutable inputs that make a retrieval run reproducible."""

    policy_version: str = POLICY_VERSION
    candidate_multiplier: int = 4
    lexical_semantic_ratio: float = 0.5
    max_per_document: int = 2
    query_overlap_rerank: bool = True
    metadata_rerank: bool = True
    business_rerank: bool = True
    min_final_score: float = 0.08
    relative_score_floor: float = 0.45
    dynamic_top_k: bool = True
    query_decomposition: bool = True
    exact_term_min_final_score: float = 0.08
    exact_term_relative_score_floor: float = 0.45
    semantic_min_final_score: float = 0.08
    semantic_relative_score_floor: float = 0.45
    cross_document_min_final_score: float = 0.08
    cross_document_relative_score_floor: float = 0.45

    def __post_init__(self) -> None:
        if not self.policy_version.strip():
            raise ValueError("RAG retrieval policy version must not be empty")
        if self.candidate_multiplier < 1:
            raise ValueError("RAG candidate multiplier must be >= 1")
        if not 0.0 <= self.lexical_semantic_ratio <= 1.0:
            raise ValueError("RAG lexical semantic ratio must be between 0 and 1")
        if self.max_per_document < 1:
            raise ValueError("RAG max per document must be >= 1")
        if not 0.0 <= self.min_final_score <= 1.0:
            raise ValueError("RAG minimum final score must be between 0 and 1")
        score_fields = {
            "relative_score_floor": self.relative_score_floor,
            "exact_term_min_final_score": self.exact_term_min_final_score,
            "exact_term_relative_score_floor": self.exact_term_relative_score_floor,
            "semantic_min_final_score": self.semantic_min_final_score,
            "semantic_relative_score_floor": self.semantic_relative_score_floor,
            "cross_document_min_final_score": self.cross_document_min_final_score,
            "cross_document_relative_score_floor": self.cross_document_relative_score_floor,
        }
        if any(not 0.0 <= value <= 1.0 for value in score_fields.values()):
            raise ValueError("RAG relevance thresholds must be between 0 and 1")

    @classmethod
    def from_env(cls) -> "RagRetrievalPolicyConfig":
        default_min_score = float(os.getenv("RAG_POLICY_MIN_FINAL_SCORE", "0.08"))
        default_relative_floor = float(os.getenv("RAG_POLICY_RELATIVE_SCORE_FLOOR", "0.45"))
        return cls(
            policy_version=os.getenv("RAG_RETRIEVAL_POLICY_VERSION", POLICY_VERSION).strip(),
            candidate_multiplier=int(os.getenv("RAG_POLICY_CANDIDATE_MULTIPLIER", "4")),
            lexical_semantic_ratio=float(os.getenv("RAG_POLICY_LEXICAL_SEMANTIC_RATIO", "0.5")),
            max_per_document=int(os.getenv("RAG_POLICY_MAX_PER_DOCUMENT", "2")),
            query_overlap_rerank=_env_bool("RAG_POLICY_QUERY_OVERLAP_RERANK", True),
            metadata_rerank=_env_bool("RAG_POLICY_METADATA_RERANK", True),
            business_rerank=_env_bool("RAG_POLICY_BUSINESS_RERANK", True),
            min_final_score=default_min_score,
            relative_score_floor=default_relative_floor,
            dynamic_top_k=_env_bool("RAG_POLICY_DYNAMIC_TOP_K", True),
            query_decomposition=_env_bool("RAG_POLICY_QUERY_DECOMPOSITION", True),
            exact_term_min_final_score=float(os.getenv("RAG_POLICY_EXACT_TERM_MIN_SCORE", str(default_min_score))),
            exact_term_relative_score_floor=float(os.getenv("RAG_POLICY_EXACT_TERM_RELATIVE_FLOOR", str(default_relative_floor))),
            semantic_min_final_score=float(os.getenv("RAG_POLICY_SEMANTIC_MIN_SCORE", str(default_min_score))),
            semantic_relative_score_floor=float(os.getenv("RAG_POLICY_SEMANTIC_RELATIVE_FLOOR", str(default_relative_floor))),
            cross_document_min_final_score=float(os.getenv("RAG_POLICY_CROSS_DOCUMENT_MIN_SCORE", str(default_min_score))),
            cross_document_relative_score_floor=float(os.getenv("RAG_POLICY_CROSS_DOCUMENT_RELATIVE_FLOOR", str(default_relative_floor))),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "candidate_multiplier": self.candidate_multiplier,
            "lexical_semantic_ratio": self.lexical_semantic_ratio,
            "max_per_document": self.max_per_document,
            "query_overlap_rerank": self.query_overlap_rerank,
            "metadata_rerank": self.metadata_rerank,
            "business_rerank": self.business_rerank,
            "min_final_score": self.min_final_score,
            "relative_score_floor": self.relative_score_floor,
            "dynamic_top_k": self.dynamic_top_k,
            "query_decomposition": self.query_decomposition,
            "exact_term_min_final_score": self.exact_term_min_final_score,
            "exact_term_relative_score_floor": self.exact_term_relative_score_floor,
            "semantic_min_final_score": self.semantic_min_final_score,
            "semantic_relative_score_floor": self.semantic_relative_score_floor,
            "cross_document_min_final_score": self.cross_document_min_final_score,
            "cross_document_relative_score_floor": self.cross_document_relative_score_floor,
        }

    def config_hash(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def thresholds_for_intent(self, intent: str) -> Tuple[float, float]:
        if intent == "exact_term":
            return (
                self.exact_term_min_final_score,
                self.exact_term_relative_score_floor,
            )
        if intent in {"cross_document", "multi_document"}:
            return (
                self.cross_document_min_final_score,
                self.cross_document_relative_score_floor,
            )
        return (
            self.semantic_min_final_score,
            self.semantic_relative_score_floor,
        )


@dataclass(frozen=True)
class RagOnlineAlignmentConfig:
    """Online switch used for shadow rollout and one-step rollback."""

    mode: str = "disabled"

    def __post_init__(self) -> None:
        if self.mode not in ALIGNMENT_MODES:
            raise ValueError(
                "RAG_ONLINE_ALIGNMENT_MODE must be one of: disabled, shadow, enforce"
            )

    @classmethod
    def from_env(cls) -> "RagOnlineAlignmentConfig":
        return cls(mode=os.getenv("RAG_ONLINE_ALIGNMENT_MODE", "disabled").strip().lower())


def normalize_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize candidates without retaining process-random Python hashes."""
    metadata = dict(item.get("metadata") or {})
    doc_id = str(item.get("doc_id") or metadata.get("doc_id") or "")
    chunk = item.get("chunk", metadata.get("chunk_index", metadata.get("chunk", 0)))
    content = str(item.get("content") or "")
    explicit_id = item.get("chunk_id") or metadata.get("chunk_id")
    if explicit_id:
        chunk_id = str(explicit_id)
    elif doc_id:
        chunk_id = f"{doc_id}:{chunk}"
    else:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:20]
        chunk_id = f"content:{digest}"
    normalized = dict(item)
    normalized.update({
        "doc_id": doc_id,
        "chunk": chunk,
        "chunk_id": chunk_id,
        "title": item.get("title") or metadata.get("title", ""),
        "content": content,
        "score": item.get("score", 0.0),
        "raw_similarity_score": item.get(
            "raw_similarity_score", item.get("score", 0.0)
        ),
        "retrieval_mode": item.get("retrieval_mode", "vector"),
        "_lex_score": item.get("_lex_score", 0.0),
        "_sem_score": item.get("_sem_score", 0.0),
        "metadata": metadata,
    })
    return normalized


def rerank_terms(query: str) -> List[str]:
    terms: List[str] = []
    for token in _TOKEN_RE.findall(query or ""):
        if len(token) < 2:
            continue
        terms.append(token)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", token):
            terms.extend(token[index:index + 2] for index in range(len(token) - 1))
    return list(dict.fromkeys(terms))


def decompose_multi_evidence_query(query: str) -> List[str]:
    """Return bounded, deterministic retrieval facets for broad evidence questions."""
    clean = " ".join(str(query or "").strip().split())
    if not clean:
        return []
    if re.search(r"(?:唯一|单一).{0,6}状态|状态.{0,6}(?:唯一|单一)", clean):
        return [clean, "正文状态", "附录状态"]
    known_facets = [
        value
        for value in (
            "制度编号", "责任部门", "区域", "基础金额", "调整金额", "合计金额",
            "主体资格", "人员条件", "财务条件", "地域", "无效投标", "例外条款",
        )
        if value in clean
    ]
    if len(known_facets) >= 2 and "综合" not in clean:
        return [clean, *known_facets[:6]]
    if not re.search(r"哪些|分别|同时|综合|共同|包括", clean):
        return [clean]

    spans: List[str] = []
    patterns = (
        r"综合\s*([^，。？！?]{3,60}?)(?:，|,)",
        r"哪些\s*([^，。？！?]{3,60}?)(?:资格条件|条件|要求|？|\?|$)",
        r"(?:包括|满足)\s*([^，。？！?]{3,60}?)(?:条件|要求|？|\?|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, clean)
        if match:
            spans.append(match.group(1))
            break
    if not spans:
        return [clean]

    facets: List[str] = []
    shared_suffix = (
        "资格条件"
        if "哪些" in clean and "资格条件" in clean and not clean.startswith("综合")
        else ""
    )
    for span in spans:
        normalized = re.sub(r"以及|并且|及其", "、", span)
        normalized = re.sub(r"\s+(?:and|or)\s+", "、", normalized, flags=re.IGNORECASE)
        normalized = normalized.replace("和", "、").replace("与", "、").replace("及", "、")
        for value in re.split(r"[、,，;/；]", normalized):
            facet = value.strip(" 的：:，,。；;？?")
            facet = re.sub(r"^(?:需要|同时|所有|相关)", "", facet).strip()
            facet = re.sub(r"资格$", "资格条件", facet)
            if shared_suffix and not facet.endswith(("资格条件", "条件", "要求", "条款", "情形")):
                facet = f"{facet}{shared_suffix}"
            if len(facet) >= 2 and facet not in facets:
                facets.append(facet)
    if len(facets) < 2:
        return [clean]
    return [clean, *facets[:6]]


def calibrate_relevance(query: str, item: Dict[str, Any]) -> float:
    """Map heterogeneous vector/BM25 scores to one bounded relevance signal."""
    terms = rerank_terms(query)
    content = metadata_text(item)
    overlap = (
        sum(1 for term in terms if term.lower() in content) / len(terms)
        if terms else 0.0
    )
    identifier_terms = [term for term in terms if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_./-]+", term)]
    if any(term.lower() in content for term in identifier_terms):
        overlap = max(overlap, 0.85)
    raw_score = float(item.get("raw_similarity_score") or 0.0)
    semantic = float(item.get("_sem_score") or raw_score)
    if semantic < 0.0:
        semantic = 0.0
    elif semantic > 1.0:
        semantic = 0.0
    lexical = max(float(item.get("_lex_score") or (raw_score if raw_score > 1.0 else 0.0)), 0.0)
    lexical = lexical / (1.0 + lexical)
    calibrated = max(semantic, (0.65 * overlap) + (0.35 * lexical))
    return round(min(max(calibrated, 0.0), 1.0), 6)


def filter_low_relevance(
    query: str,
    items: List[Dict[str, Any]],
    *,
    min_score: float,
    relative_floor: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Drop weak and score-cliff candidates before final document balancing."""
    calibrated: List[Dict[str, Any]] = []
    for item in items:
        clone = dict(item)
        evo_final = clone.get("evo_final_relevance")
        base_relevance = (
            round(min(max(float(evo_final), 0.0), 1.0), 6)
            if evo_final is not None
            else calibrate_relevance(query, clone)
        )
        clone["calibrated_relevance"] = round(max(
            base_relevance,
            float(clone.get("facet_relevance") or 0.0),
        ), 6)
        calibrated.append(clone)
    if not calibrated:
        return [], []
    best = max(float(item["calibrated_relevance"]) for item in calibrated)
    cutoff = max(float(min_score), best * float(relative_floor))
    kept: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for item in calibrated:
        score = float(item["calibrated_relevance"])
        if score + 1e-12 >= cutoff:
            kept.append(item)
        else:
            excluded.append({
                "chunk_id": item.get("chunk_id", ""),
                "doc_id": item.get("doc_id", ""),
                "reason": "below_relevance_cutoff",
                "calibrated_relevance": score,
                "cutoff": round(cutoff, 6),
            })
    return kept, excluded


def rerank_by_query_overlap(query: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    query_tokens = rerank_terms(query)
    if not query_tokens:
        return items

    def score(item: Dict[str, Any]) -> Tuple[float, float, float]:
        content = str(item.get("content") or "").lower()
        hits = sum(1 for token in query_tokens if token.lower() in content)
        overlap = hits / len(query_tokens)
        return (
            overlap,
            float(item.get("_lex_score") or 0.0),
            float(item.get("score") or 0.0),
        )

    return sorted(items, key=score, reverse=True)


def facet_coverage_priorities(
    facets: Sequence[str],
    groups: Sequence[List[Dict[str, Any]]],
    *,
    hydrated_items: Sequence[Dict[str, Any]] = (),
) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """Reserve evidence-bearing chunks per facet before global reranking."""
    priority_ids: List[str] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    hydrated = [normalize_item(item) for item in hydrated_items]
    for facet, raw_group in zip(facets, groups):
        normalized_group = [normalize_item(item) for item in raw_group]
        expanded_group = list(normalized_group)
        expanded_ids = {item["chunk_id"] for item in expanded_group}
        for item in normalized_group:
            if not _looks_like_section_heading(str(item.get("content") or "")):
                continue
            neighbor = _next_structured_item(item, hydrated)
            if neighbor is None:
                continue
            if _looks_like_section_heading(str(neighbor.get("content") or "")):
                continue
            clone = dict(neighbor)
            clone["_facet_heading_neighbor"] = True
            clone["facet_relevance"] = max(
                calibrate_relevance(facet, clone),
                calibrate_relevance(facet, item),
                0.25,
            )
            expanded_group.append(clone)
            expanded_ids.add(clone["chunk_id"])
        quota = 2 if re.search(r"无效|排除|例外情形|invalid|exclusion", facet, re.IGNORECASE) else 1
        ranked = sorted(
            expanded_group,
            key=lambda item: _facet_evidence_score(facet, item),
            reverse=True,
        )
        for item in ranked[:quota]:
            chunk_id = str(item.get("chunk_id") or "")
            if not chunk_id:
                continue
            clone = dict(item)
            clone["facet_relevance"] = max(
                float(clone.get("facet_relevance") or 0.0),
                calibrate_relevance(facet, clone),
                0.25,
            )
            clone["facet_query"] = facet
            by_id[chunk_id] = clone
            if chunk_id not in priority_ids:
                priority_ids.append(chunk_id)
    return priority_ids, by_id


def _facet_evidence_score(facet: str, item: Dict[str, Any]) -> Tuple[float, float, float]:
    content = str(item.get("content") or "").strip()
    normalized = content.lower()
    terms = rerank_terms(facet)
    overlap = sum(term.lower() in normalized for term in terms) / max(len(terms), 1)
    evidence_bonus = 0.0
    if re.search(r"[:：|]\s*[^\s|]{2,}", content):
        evidence_bonus += 0.25
    if len(content) >= 12:
        evidence_bonus += 0.05
    if item.get("_facet_heading_neighbor"):
        evidence_bonus += 0.55
    heading_penalty = 0.0
    if _looks_like_section_heading(content):
        heading_penalty = 0.60
    return (
        overlap + evidence_bonus - heading_penalty,
        float(item.get("_lex_score") or 0.0),
        float(item.get("raw_similarity_score") or item.get("score") or 0.0),
    )


def _numeric_chunk(item: Dict[str, Any]) -> Optional[int]:
    value = item.get("chunk", (item.get("metadata") or {}).get("chunk_index"))
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _metadata_int(item: Dict[str, Any], key: str) -> Optional[int]:
    value = (item.get("metadata") or {}).get(key)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _next_structured_item(
    heading: Dict[str, Any], hydrated: Sequence[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Return the item immediately following a heading in its native structure.

    Search-result chunk ordinals and parser block ordinals are not guaranteed to
    share the same origin.  Prefer the stable parser locators and use the chunk
    ordinal only for legacy records that do not carry structural metadata.
    """
    same_document = [
        item for item in hydrated if document_key(item) == document_key(heading)
    ]

    paragraph_index = _metadata_int(heading, "paragraph_index")
    if paragraph_index is not None:
        candidates = [
            item
            for item in same_document
            if (_metadata_int(item, "paragraph_index") or -1) > paragraph_index
        ]
        if candidates:
            return min(candidates, key=lambda item: _metadata_int(item, "paragraph_index") or 0)

    sheet_index = _metadata_int(heading, "sheet_index")
    row_index = _metadata_int(heading, "row_index")
    if sheet_index is not None and row_index is not None:
        candidates = [
            item
            for item in same_document
            if _metadata_int(item, "sheet_index") == sheet_index
            and (_metadata_int(item, "row_index") or -1) > row_index
        ]
        if candidates:
            return min(candidates, key=lambda item: _metadata_int(item, "row_index") or 0)

    chunk = _numeric_chunk(heading)
    if chunk is None:
        return None
    candidates = [
        item
        for item in same_document
        if (_numeric_chunk(item) if _numeric_chunk(item) is not None else -1) > chunk
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda item: _numeric_chunk(item) or 0)


def _looks_like_section_heading(content: str) -> bool:
    text = str(content or "").strip()
    return bool(
        re.fullmatch(r"第[^\n]{1,20}章[^\n]{0,30}", text)
        or re.search(
            r"(?:^|\|)\s*(?:字段\s*)?(?:\([^)]*\)\s*)?[:：]?\s*章节\s*(?:\||$)",
            text,
        )
        or re.match(r"^A1\s*[:：]\s*章节\b", text)
    )


def prioritize_facet_coverage(
    items: List[Dict[str, Any]], priority_ids: Sequence[str]
) -> List[Dict[str, Any]]:
    by_id = {str(item.get("chunk_id") or ""): item for item in items}
    ordered = [by_id[chunk_id] for chunk_id in priority_ids if chunk_id in by_id]
    seen = {str(item.get("chunk_id") or "") for item in ordered}
    ordered.extend(item for item in items if str(item.get("chunk_id") or "") not in seen)
    return ordered


def dynamic_evidence_budget(
    decomposed_queries: Sequence[str], requested_top_k: int
) -> int:
    """Bound final context to the evidence shape implied by query facets."""
    facets = list(decomposed_queries[1:])
    if not facets:
        return 1
    budget = sum(
        2 if re.search(r"无效|排除|例外情形|invalid|exclusion", facet, re.IGNORECASE) else 1
        for facet in facets
    )
    return min(max(budget, 1), max(int(requested_top_k), 1))


def document_key(item: Dict[str, Any]) -> str:
    return str(
        item.get("doc_id")
        or (item.get("metadata") or {}).get("doc_id")
        or item.get("chunk_id")
        or ""
    )


def deduplicate_by_document(
    items: List[Dict[str, Any]], *, top_k: int, max_per_document: int = 2
) -> List[Dict[str, Any]]:
    """Apply a strict per-document cap to prevent one noisy source dominating context."""
    selected: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    for item in items:
        key = document_key(item)
        if counts.get(key, 0) >= max_per_document:
            continue
        selected.append(item)
        counts[key] = counts.get(key, 0) + 1
        if len(selected) >= top_k:
            return selected[:top_k]
    return selected[:top_k]


def metadata_text(item: Dict[str, Any]) -> str:
    metadata = item.get("metadata") or {}
    parts = [
        item.get("title", ""), item.get("content", ""), metadata.get("doc_type", ""),
        metadata.get("rule_type", ""), metadata.get("city_code", ""),
        metadata.get("merchant_id", ""), metadata.get("voucher_id", ""),
        metadata.get("status", ""), metadata.get("channel", ""), metadata.get("entity", ""),
    ]
    return " ".join(str(part) for part in parts if part is not None).lower()


def metadata_match_score(route: RagQueryRoute, item: Dict[str, Any]) -> float:
    metadata = item.get("metadata") or {}
    text = metadata_text(item)
    score = 0.0
    for key, expected in route.metadata_filter.items():
        value = str(metadata.get(key, "")).lower()
        expected_lower = str(expected).lower()
        if not expected_lower:
            continue
        if key == "status":
            if expected_lower == "expired" and "expired" in value:
                score += 0.8
            elif expected_lower == "active" and "expired" in value:
                score -= 0.8
            continue
        if expected_lower in value:
            score += 0.8
    for rule_type in route.preferred_rule_types:
        if rule_type.lower() in text:
            score += 0.6
    for entity in route.entities:
        if entity.lower() in text:
            score += 0.8
    return score


def rerank_by_metadata(route: RagQueryRoute, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def score(pair: Tuple[int, Dict[str, Any]]) -> Tuple[float, float, float]:
        index, item = pair
        return (
            (1.0 / (index + 1)) + (0.15 * metadata_match_score(route, item)),
            float(item.get("_lex_score") or 0.0),
            float(item.get("score") or 0.0),
        )
    return [item for _, item in sorted(enumerate(items), key=score, reverse=True)]


def business_rerank(
    query: str, route: RagQueryRoute, items: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    query_terms = rerank_terms(query)

    def score(pair: Tuple[int, Dict[str, Any]]) -> Tuple[float, float, float]:
        index, item = pair
        metadata = item.get("metadata") or {}
        text = metadata_text(item)
        term_hits = sum(1 for term in query_terms if term.lower() in text)
        term_score = term_hits / len(query_terms) if query_terms else 0.0
        metadata_score = metadata_match_score(route, item)
        base = float(item.get("score") or 0.0)
        lex = float(item.get("_lex_score") or 0.0)
        doc_type = str(metadata.get("doc_type", "")).lower()
        status = str(metadata.get("status", "")).lower()
        penalty = 0.0
        if route.metadata_filter.get("status") == "active" and "expired" in status:
            penalty += 0.08
        if route.intent == "exact_term" and doc_type == "project_doc" and "project" not in route.preferred_rule_types:
            penalty += 0.08
        if route.intent == "exact_term" and doc_type == "media_policy" and "media" not in route.preferred_rule_types:
            penalty += 0.05
        total = (
            (1.0 / (index + 1))
            + (0.05 * metadata_score)
            + (0.05 * term_score)
            + (0.02 * lex)
            + (0.01 * base)
            - penalty
        )
        return total, metadata_score, base

    return [item for _, item in sorted(enumerate(items), key=score, reverse=True)]


def merge_ranked_items(*groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen = set()
    for group in groups:
        for raw in group:
            item = normalize_item(raw)
            key = item["chunk_id"]
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
    return merged


def _route_dict(route: RagQueryRoute) -> Dict[str, Any]:
    return {
        "intent": route.intent,
        "retrieval_mode": route.retrieval_mode,
        "use_rerank": route.use_rerank,
        "metadata_filter": dict(route.metadata_filter),
        "preferred_rule_types": list(route.preferred_rule_types),
        "entities": list(route.entities),
        "reason": route.reason,
    }


def _trace_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "rank": rank,
            "chunk_id": item.get("chunk_id", ""),
            "doc_id": item.get("doc_id", ""),
            "score": round(float(item.get("score") or 0.0), 6),
            "raw_similarity_score": round(
                float(item.get("raw_similarity_score") or item.get("score") or 0.0), 6
            ),
            "calibrated_relevance": (
                round(float(item["calibrated_relevance"]), 6)
                if item.get("calibrated_relevance") is not None else None
            ),
            "evo_relevance": (
                round(float(item["evo_relevance"]), 6)
                if item.get("evo_relevance") is not None else None
            ),
            "evo_final_relevance": (
                round(float(item["evo_final_relevance"]), 6)
                if item.get("evo_final_relevance") is not None else None
            ),
            "evo_rank": item.get("evo_rank"),
            "rerank_score": (
                round(float(item["rerank_score"]), 8)
                if item.get("rerank_score") is not None else None
            ),
            "rerank_rank": item.get("rerank_rank"),
        }
        for rank, item in enumerate(items, start=1)
    ]


def compare_rankings(
    control: List[Dict[str, Any]], treatment: List[Dict[str, Any]]
) -> Dict[str, Any]:
    control_ids = [normalize_item(item)["chunk_id"] for item in control]
    treatment_ids = [normalize_item(item)["chunk_id"] for item in treatment]
    union = set(control_ids) | set(treatment_ids)
    overlap = set(control_ids) & set(treatment_ids)
    return {
        "changed": control_ids != treatment_ids,
        "control_chunk_ids": control_ids,
        "treatment_chunk_ids": treatment_ids,
        "top_k_jaccard": round(len(overlap) / len(union), 6) if union else 1.0,
    }


def classify_answerability(
    items: List[Dict[str, Any]],
    query: str = "",
) -> Tuple[str, str]:
    """Return a machine-readable evidence state without inspecting answer wording."""
    if not items:
        return "insufficient", "no_relevant_evidence"
    evidence_text = "\n".join(
        str(item.get("content") or item.get("content_preview") or "")
        for item in items
    )
    conflict_relevant_query = bool(re.search(
        r"唯一|单一|状态|冲突|矛盾|一致|unique|single|status|conflict",
        query,
        re.IGNORECASE,
    ))
    if conflict_relevant_query and re.search(
        r"(?:存在|发生|出现|明确)(?:状态|内容|证据)?冲突|"
        r"不得推断(?:出)?(?:一个)?(?:唯一|单一)|"
        r"cannot\s+(?:infer|determine).*?(?:unique|single)",
        evidence_text,
        re.IGNORECASE,
    ):
        return "conflict", "explicit_conflict_statement"
    if re.search(r"唯一|单一|unique|single", query, re.IGNORECASE):
        body_status = _labeled_evidence_value(evidence_text, "正文状态")
        appendix_status = _labeled_evidence_value(evidence_text, "附录状态")
        if body_status and appendix_status and body_status != appendix_status:
            return "conflict", "contradictory_component_statuses"
    conflict_groups: Dict[str, set[str]] = {}
    for item in items:
        metadata = item.get("metadata") or {}
        if bool(metadata.get("conflict")):
            return "conflict", "explicit_conflict_marker"
        group = str(metadata.get("conflict_group") or "").strip()
        value = str(metadata.get("conflict_value") or metadata.get("status") or "").strip().lower()
        if group and value:
            conflict_groups.setdefault(group, set()).add(value)
    if any(len(values) > 1 for values in conflict_groups.values()):
        return "conflict", "contradictory_scoped_evidence"
    return "sufficient", "relevant_evidence_found"


def _labeled_evidence_value(text: str, label: str) -> str:
    patterns = (
        rf"{re.escape(label)}.*?\|\s*值[^:：\n]*[:：]\s*([^|\n]+)",
        rf"{re.escape(label)}\s*[:：]\s*([^|\n]+)",
        rf"{re.escape(label)}\s*\|\s*([^|\n]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return re.sub(r"[\s*_`]+", "", match.group(1)).strip("。；;,，")
    return ""


class RagRetrievalPolicy:
    """Execute the treatment retrieval path and emit an auditable trace."""

    def __init__(
        self,
        config: Optional[RagRetrievalPolicyConfig] = None,
        *,
        evo_reranker: Optional[EvoDocumentReranker] = None,
        cross_encoder_reranker: Optional[CrossEncoderReranker] = None,
    ):
        self.config = config or RagRetrievalPolicyConfig.from_env()
        self.evo_reranker = evo_reranker or EvoDocumentReranker()
        self.cross_encoder_reranker = cross_encoder_reranker or CrossEncoderReranker()

    async def search(
        self,
        *,
        query: str,
        top_k: int,
        vector_search: VectorSearch,
        bm25_search: LexicalSearch,
        requested_mode: str = "hybrid",
        evo_context_loader: Optional[EvoContextLoader] = None,
        candidate_k: Optional[int] = None,
        single_document_scope: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        started = time.monotonic()
        requested_top_k = max(int(top_k or 5), 1)
        resolved_candidate_k = max(
            int(candidate_k or requested_top_k * self.config.candidate_multiplier),
            requested_top_k,
        )
        route = route_rag_query(query)
        explicit_mode = requested_mode if requested_mode in {"semantic_only", "lexical_only"} else None
        selected_mode = explicit_mode or route.retrieval_mode
        stages: List[Dict[str, Any]] = []
        facet_priority_ids: List[str] = []

        decomposed_queries = (
            decompose_multi_evidence_query(query)
            if self.config.query_decomposition else [query]
        )

        if len(decomposed_queries) > 1 and selected_mode != "lexical_heavy":
            per_query_k = max(
                requested_top_k,
                (resolved_candidate_k + len(decomposed_queries) - 1) // len(decomposed_queries),
                10,
            )

            async def retrieve_facet(facet: str) -> List[Dict[str, Any]]:
                retriever = HybridRetriever(
                    vector_search=vector_search,
                    bm25_search=bm25_search,
                    mode=selected_mode,
                )
                return await retriever.search(facet, top_k=per_query_k, mode=selected_mode)

            groups = await asyncio.gather(*(retrieve_facet(facet) for facet in decomposed_queries))
            normalized = merge_ranked_items(*groups)
            hydrated_items: List[Dict[str, Any]] = []
            if evo_context_loader is not None:
                try:
                    hydrated_items = await evo_context_loader(normalized)
                except Exception:
                    logger.warning("facet context expansion failed", exc_info=True)
            facet_priority_ids, facet_items = facet_coverage_priorities(
                decomposed_queries[1:],
                groups[1:],
                hydrated_items=hydrated_items,
            )
            if facet_items:
                normalized_by_id = {item["chunk_id"]: item for item in normalized}
                for chunk_id, item in facet_items.items():
                    if chunk_id in normalized_by_id:
                        if item.get("_facet_heading_neighbor"):
                            normalized_by_id[chunk_id].update(item)
                        else:
                            normalized_by_id[chunk_id].update({
                                "facet_relevance": item.get("facet_relevance"),
                                "facet_query": item.get("facet_query"),
                            })
                    else:
                        normalized.append(item)
            stages.append({
                "name": "query_decomposition",
                "queries": decomposed_queries,
                "per_query_k": per_query_k,
                "facet_priority_ids": facet_priority_ids,
                "hydrated_item_count": len(hydrated_items),
                "items": _trace_items(normalized),
            })

        elif selected_mode == "lexical_heavy":
            lexical = bm25_search(query, resolved_candidate_k)
            semantic_k = max(
                requested_top_k,
                int(resolved_candidate_k * self.config.lexical_semantic_ratio),
            )
            semantic = await vector_search(query, semantic_k)
            normalized = merge_ranked_items(lexical, semantic)
            stages.append({"name": "lexical_candidates", "items": _trace_items([normalize_item(i) for i in lexical])})
            stages.append({"name": "semantic_candidates", "items": _trace_items([normalize_item(i) for i in semantic])})
        else:
            retriever = HybridRetriever(
                vector_search=vector_search,
                bm25_search=bm25_search,
                mode=selected_mode,
            )
            results = await retriever.search(
                query, top_k=resolved_candidate_k, mode=selected_mode
            )
            normalized = [normalize_item(item) for item in results]
            stages.append({"name": "retrieval_candidates", "items": _trace_items(normalized)})

        for item in normalized:
            item["route_intent"] = route.intent
            item["route_mode"] = route.retrieval_mode
            item["metadata_filter"] = dict(route.metadata_filter)

        if route.use_rerank and self.config.query_overlap_rerank:
            normalized = rerank_by_query_overlap(query, normalized)
            stages.append({"name": "query_overlap_rerank", "items": _trace_items(normalized)})
        if self.config.metadata_rerank:
            normalized = rerank_by_metadata(route, normalized)
            stages.append({"name": "metadata_rerank", "items": _trace_items(normalized)})
        if self.config.business_rerank:
            normalized = business_rerank(query, route, normalized)
            stages.append({"name": "business_rerank", "items": _trace_items(normalized)})

        # The cross-encoder is the final semantic ranking authority. Keeping it
        # after deterministic refinements prevents later stable sorts from
        # silently restoring the pre-BGE order.
        cross_encoder_trace: Dict[str, Any] = {"status": "disabled"}
        if route.use_rerank and self.cross_encoder_reranker.enabled:
            normalized, cross_encoder_trace = await self.cross_encoder_reranker.rerank_async(
                query,
                normalized,
            )
            stages.append({
                "name": "bge_cross_encoder_rerank",
                "mode": self.cross_encoder_reranker.config.mode,
                "status": cross_encoder_trace.get("status"),
                "items": cross_encoder_trace.get("scores") or [],
            })

        evo_trace: Dict[str, Any] = {"status": "disabled"}
        evo_allowed, _ = should_rerank_document(route.intent, query, normalized)
        if self.evo_reranker.enabled and evo_allowed:
            context_items: List[Dict[str, Any]] = []
            context_loader_error = ""
            if evo_context_loader is not None:
                try:
                    context_items = await evo_context_loader(normalized)
                except Exception as exc:
                    context_loader_error = type(exc).__name__
                    logger.warning("Evo document context loading failed: %s", context_loader_error)
            for item in normalized:
                item["_evo_base_relevance"] = calibrate_relevance(query, item)
            normalized, evo_trace = await self.evo_reranker.rerank(
                query=query,
                intent=route.intent,
                candidates=normalized,
                context_items=context_items,
                return_budget=requested_top_k,
            )
            if context_loader_error:
                evo_trace["context_loader_failure_type"] = context_loader_error
            stages.append({"name": "evo_context_rerank", "items": _trace_items(normalized)})

        min_score, relative_floor = self.config.thresholds_for_intent(route.intent)
        eligible, relevance_excluded = filter_low_relevance(
            query,
            normalized,
            min_score=min_score,
            relative_floor=relative_floor if self.config.dynamic_top_k else 0.0,
        )
        if facet_priority_ids:
            eligible = prioritize_facet_coverage(eligible, facet_priority_ids)
        stages.append({"name": "relevance_cutoff", "items": _trace_items(eligible)})
        effective_max_per_document = (
            requested_top_k if single_document_scope else self.config.max_per_document
        )
        final_budget = (
            dynamic_evidence_budget(decomposed_queries, requested_top_k)
            if self.config.dynamic_top_k and single_document_scope
            else requested_top_k
        )
        selected = deduplicate_by_document(
            eligible,
            top_k=final_budget,
            max_per_document=effective_max_per_document,
        )
        stages.append({"name": "per_document_limit", "items": _trace_items(selected)})
        selected_ids = {item["chunk_id"] for item in selected}
        selected_doc_counts: Dict[str, int] = {}
        for item in selected:
            key = document_key(item)
            selected_doc_counts[key] = selected_doc_counts.get(key, 0) + 1
        excluded = list(relevance_excluded)
        relevance_excluded_ids = {str(item.get("chunk_id") or "") for item in relevance_excluded}
        for item in eligible:
            if item["chunk_id"] in selected_ids:
                continue
            if item["chunk_id"] in relevance_excluded_ids:
                continue
            key = document_key(item)
            reason = (
                "per_document_limit"
                if selected_doc_counts.get(key, 0) >= self.config.max_per_document
                else "outside_final_top_k"
            )
            excluded.append({
                "chunk_id": item["chunk_id"],
                "doc_id": item["doc_id"],
                "reason": reason,
            })
        answerability, answerability_reason = classify_answerability(selected, query=query)
        for item in selected:
            item["answerability"] = answerability
        trace = {
            "schema_version": "2.0",
            "policy_version": self.config.policy_version,
            "policy_config_hash": self.config.config_hash(),
            "policy_config": self.config.to_dict(),
            "cross_encoder_config": self.cross_encoder_reranker.config.to_public_dict(),
            "cross_encoder_config_hash": self.cross_encoder_reranker.config.config_hash(),
            "cross_encoder_rerank": cross_encoder_trace,
            "evo_config": self.evo_reranker.config.to_public_dict(),
            "evo_config_hash": self.evo_reranker.config.config_hash(),
            "requested_mode": requested_mode,
            "selected_mode": selected_mode,
            "decomposed_queries": decomposed_queries,
            "facet_priority_ids": facet_priority_ids,
            "requested_top_k": requested_top_k,
            "effective_final_budget": final_budget,
            "candidate_k": resolved_candidate_k,
            "candidate_pool_count": len(normalized),
            "single_document_scope": bool(single_document_scope),
            "effective_max_per_document": effective_max_per_document,
            "security_scope": "enforced_by_retrieval_callbacks_before_policy",
            "route": _route_dict(route),
            "evo_rerank": evo_trace,
            "stages": stages,
            "final": _trace_items(selected),
            "excluded": excluded,
            "evidence_available": bool(selected),
            "answerability": answerability,
            "answerability_reason": answerability_reason,
            "termination_reason": answerability_reason,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
        }
        return selected, trace
