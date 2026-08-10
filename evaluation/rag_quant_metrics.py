"""
Fact-level RAG quality metrics for retrieval and generated-answer checks.

The implementation is deterministic and offline-friendly: it does not call an
LLM.  LLM/RAGChecker based semantic entailment can be layered on later, but CI
and Docker smoke checks need a stable local baseline first.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence


_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-.]+|[\u4e00-\u9fff]{2,}")
_CLAIM_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")


@dataclass
class RagQuantMetrics:
    """Aggregated RAG quality metrics."""

    context_recall_at_k: float = 0.0
    context_precision_at_k: float = 0.0
    faithfulness: float = 0.0
    unsupported_claim_count: int = 0
    unsupported_claim_rate: float = 0.0
    missing_fact_count: int = 0
    noise_chunk_count: int = 0
    top1_context_accuracy: float = 0.0
    answer_correctness: float = 0.0
    citation_accuracy: float = 0.0
    refusal_accuracy: float = 0.0
    refusal_case_count: int = 0
    precision_at_returned: float = 0.0
    context_precision_at_returned: float = 0.0
    evidence_noise_rate: float = 0.0
    fact_recall: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "context_recall_at_k": round(self.context_recall_at_k, 4),
            "context_precision_at_k": round(self.context_precision_at_k, 4),
            "faithfulness": round(self.faithfulness, 4),
            "unsupported_claim_count": self.unsupported_claim_count,
            "unsupported_claim_rate": round(self.unsupported_claim_rate, 4),
            "missing_fact_count": self.missing_fact_count,
            "noise_chunk_count": self.noise_chunk_count,
            "top1_context_accuracy": round(self.top1_context_accuracy, 4),
            "answer_correctness": round(self.answer_correctness, 4),
            "citation_accuracy": round(self.citation_accuracy, 4),
            "refusal_accuracy": round(self.refusal_accuracy, 4),
            "refusal_case_count": self.refusal_case_count,
            "precision_at_returned": round(self.precision_at_returned, 4),
            "context_precision_at_returned": round(self.context_precision_at_returned, 4),
            "evidence_noise_rate": round(self.evidence_noise_rate, 4),
            "fact_recall": round(self.fact_recall, 4),
        }


def normalize_text(value: Any) -> str:
    """Normalize text for deterministic lexical matching."""
    text = "" if value is None else str(value)
    text = text.lower()
    text = re.sub(r"\s+", "", text)
    return text


def tokenize(value: Any) -> List[str]:
    """Return coarse Chinese/ASCII tokens suitable for local matching."""
    return [m.group(0).lower() for m in _TOKEN_RE.finditer(str(value or ""))]


def fact_supported(fact: str, contexts: Sequence[str], *, min_token_overlap: float = 0.5) -> bool:
    """Return whether one fact is supported by any retrieved context chunk."""
    if not fact or not contexts:
        return False

    normalized_fact = normalize_text(fact)
    normalized_contexts = [normalize_text(c) for c in contexts]
    if any(normalized_fact and normalized_fact in context for context in normalized_contexts):
        return True

    fact_tokens = [t for t in tokenize(fact) if len(t) >= 2]
    if not fact_tokens:
        return False

    for context in normalized_contexts:
        hits = sum(1 for token in fact_tokens if normalize_text(token) in context)
        if hits / len(fact_tokens) >= min_token_overlap:
            return True
    return False


def context_recall_at_k(gold_facts: Sequence[str], retrieved_contexts: Sequence[str], k: int) -> float:
    """How many expected facts are supported by Top-K retrieved chunks."""
    facts = [fact for fact in gold_facts if str(fact).strip()]
    if not facts:
        return 0.0
    contexts = list(retrieved_contexts[:k])
    hits = sum(1 for fact in facts if fact_supported(fact, contexts))
    return hits / len(facts)


def _chunk_relevant(
    *,
    chunk: str,
    query: str,
    gold_facts: Sequence[str],
    expected_doc_ids: Sequence[str],
    doc_id: str = "",
) -> bool:
    if doc_id and doc_id in set(expected_doc_ids):
        return True
    if any(fact_supported(fact, [chunk]) for fact in gold_facts):
        return True

    query_tokens = [t for t in tokenize(query) if len(t) >= 2]
    if not query_tokens:
        return False
    normalized_chunk = normalize_text(chunk)
    hits = sum(1 for token in query_tokens if normalize_text(token) in normalized_chunk)
    return hits / len(query_tokens) >= 0.34


def context_precision_at_k(
    *,
    query: str,
    gold_facts: Sequence[str],
    retrieved_items: Sequence[Dict[str, Any]],
    k: int,
    expected_doc_ids: Sequence[str] = (),
) -> float:
    """How many Top-K chunks are useful for the query or expected facts."""
    top_items = list(retrieved_items[:k])
    if not top_items:
        return 0.0
    relevant = 0
    for item in top_items:
        content = str(item.get("content") or "")
        doc_id = str(item.get("doc_id") or item.get("metadata", {}).get("doc_id") or "")
        if _chunk_relevant(
            chunk=content,
            query=query,
            gold_facts=gold_facts,
            expected_doc_ids=expected_doc_ids,
            doc_id=doc_id,
        ):
            relevant += 1
    return relevant / len(top_items)


def split_claims(answer: str) -> List[str]:
    """Split a generated answer into coarse factual claims."""
    return [part.strip() for part in _CLAIM_SPLIT_RE.split(answer or "") if part.strip()]


def faithfulness_score(answer: str, contexts: Sequence[str]) -> Dict[str, Any]:
    """Measure whether answer claims are supported by retrieved contexts."""
    claims = split_claims(answer)
    if not claims:
        return {
            "faithfulness": 0.0,
            "unsupported_claim_count": 0,
            "unsupported_claim_rate": 0.0,
            "claims": [],
            "unsupported_claims": [],
        }

    unsupported = [claim for claim in claims if not fact_supported(claim, contexts, min_token_overlap=0.5)]
    supported = len(claims) - len(unsupported)
    return {
        "faithfulness": supported / len(claims),
        "unsupported_claim_count": len(unsupported),
        "unsupported_claim_rate": len(unsupported) / len(claims),
        "claims": claims,
        "unsupported_claims": unsupported,
    }


def answer_correctness_score(
    answer: str,
    *,
    must_include: Sequence[str] = (),
    must_not_include: Sequence[str] = (),
) -> float:
    """Deterministic answer correctness using golden include/exclude checks."""
    normalized_answer = normalize_text(answer)
    include_terms = [term for term in must_include if str(term).strip()]
    exclude_terms = [term for term in must_not_include if str(term).strip()]

    include_ok = all(fact_supported(str(term), [answer], min_token_overlap=0.34) for term in include_terms)
    exclude_ok = all(normalize_text(term) not in normalized_answer for term in exclude_terms)
    return 1.0 if include_ok and exclude_ok else 0.0


def citation_accuracy_score(
    retrieved_doc_ids: Sequence[str],
    expected_doc_ids: Sequence[str],
    *,
    k: int = 5,
) -> float:
    """How much of the expected source set is present in Top-K citations."""
    expected = [doc_id for doc_id in expected_doc_ids if str(doc_id).strip()]
    if not expected:
        return 0.0
    retrieved = set(str(doc_id) for doc_id in retrieved_doc_ids[:k])
    hits = sum(1 for doc_id in expected if doc_id in retrieved)
    return hits / len(expected)


_REFUSAL_TAGS = {"拒答", "缺少上下文"}
_REFUSAL_TERMS = ("信息不足", "无法支持", "不可用", "权限不足", "需要补充", "未明确", "不能编造")


def is_refusal_case(*, query: str, tags: Sequence[str], must_include: Sequence[str]) -> bool:
    """Return whether a case expects conservative no-answer behavior."""
    tag_set = set(tags or [])
    if tag_set & _REFUSAL_TAGS:
        return True
    text = normalize_text(query)
    if any(normalize_text(term) in text for term in ("不存在", "未知", "没有上下文", "缺少上下文")):
        return True
    return any(any(term in str(item) for term in _REFUSAL_TERMS) for item in must_include)


def refusal_accuracy_score(answer: str) -> float:
    """Whether a refusal case produced a conservative refusal signal."""
    normalized_answer = normalize_text(answer)
    return 1.0 if any(normalize_text(term) in normalized_answer for term in _REFUSAL_TERMS) else 0.0


def build_extractive_answer(gold_facts: Sequence[str], retrieved_contexts: Sequence[str]) -> str:
    """Build a deterministic extractive answer used for offline faithfulness checks."""
    supported = [fact for fact in gold_facts if fact_supported(fact, retrieved_contexts)]
    if supported:
        return "。".join(supported) + "。"
    first_context = next((ctx.strip() for ctx in retrieved_contexts if ctx and ctx.strip()), "")
    if not first_context:
        return ""
    return first_context[:240]


def evaluate_case_quant(
    *,
    query: str,
    retrieved_items: Sequence[Dict[str, Any]],
    gold_facts: Sequence[str],
    expected_doc_ids: Sequence[str],
    k: int = 5,
    answer: Optional[str] = None,
    answer_must_include: Sequence[str] = (),
    answer_must_not_include: Sequence[str] = (),
    tags: Sequence[str] = (),
    answerability: str = "",
) -> Dict[str, Any]:
    """Evaluate one RAG case at fact and answer level."""
    contexts = [str(item.get("content") or "") for item in retrieved_items[:k]]
    generated_answer = answer if answer is not None else build_extractive_answer(gold_facts, contexts)
    faith = faithfulness_score(generated_answer, contexts)
    missing_facts = [fact for fact in gold_facts if not fact_supported(fact, contexts)]
    retrieved_doc_ids = [
        str(item.get("doc_id") or item.get("metadata", {}).get("doc_id") or "")
        for item in retrieved_items[:k]
    ]

    precision = context_precision_at_k(
        query=query,
        gold_facts=gold_facts,
        retrieved_items=retrieved_items,
        k=k,
        expected_doc_ids=expected_doc_ids,
    )
    noise_count = max(0, min(k, len(retrieved_items)) - int(round(precision * min(k, len(retrieved_items)))))
    top1_context_accuracy = context_precision_at_k(
        query=query,
        gold_facts=gold_facts,
        retrieved_items=retrieved_items,
        k=1,
        expected_doc_ids=expected_doc_ids,
    )
    answer_correctness = answer_correctness_score(
        generated_answer,
        must_include=answer_must_include,
        must_not_include=answer_must_not_include,
    )
    citation_accuracy = citation_accuracy_score(retrieved_doc_ids, expected_doc_ids, k=k)
    refusal_case = is_refusal_case(query=query, tags=tags, must_include=answer_must_include)
    if refusal_case and answerability:
        refusal_accuracy = 1.0 if answerability in {"insufficient", "conflict", "unsupported_scope"} else 0.0
    else:
        refusal_accuracy = refusal_accuracy_score(generated_answer) if refusal_case else None
    returned_count = min(k, len(retrieved_items))
    precision_returned = (
        sum(1 for doc_id in retrieved_doc_ids if doc_id in set(expected_doc_ids)) / returned_count
        if returned_count else 0.0
    )

    return {
        "context_recall_at_k": context_recall_at_k(gold_facts, contexts, k),
        "context_precision_at_k": precision,
        "legacy_precision_at_5": precision_returned * returned_count / 5.0,
        "precision_at_returned": precision_returned,
        "context_precision_at_returned": precision,
        "evidence_noise_rate": 1.0 - precision if returned_count else 0.0,
        "fact_recall": context_recall_at_k(gold_facts, contexts, k),
        "faithfulness": faith["faithfulness"],
        "unsupported_claim_count": faith["unsupported_claim_count"],
        "unsupported_claim_rate": faith["unsupported_claim_rate"],
        "missing_fact_count": len(missing_facts),
        "missing_facts": missing_facts,
        "noise_chunk_count": noise_count,
        "top1_context_accuracy": top1_context_accuracy,
        "answer_correctness": answer_correctness,
        "citation_accuracy": citation_accuracy,
        "refusal_accuracy": refusal_accuracy,
        "is_refusal_case": refusal_case,
        "answerability": answerability or ("sufficient" if retrieved_items else "insufficient"),
        "answer": generated_answer,
        "unsupported_claims": faith["unsupported_claims"],
    }


def aggregate_quant_results(per_case: Iterable[Dict[str, Any]]) -> RagQuantMetrics:
    """Aggregate per-case quant metrics."""
    rows = list(per_case)
    if not rows:
        return RagQuantMetrics()
    n = len(rows)
    refusal_rows = [row for row in rows if row.get("refusal_accuracy") is not None]
    refusal_n = len(refusal_rows) or 1
    return RagQuantMetrics(
        context_recall_at_k=sum(float(r.get("context_recall_at_k", 0.0)) for r in rows) / n,
        context_precision_at_k=sum(float(r.get("context_precision_at_k", 0.0)) for r in rows) / n,
        faithfulness=sum(float(r.get("faithfulness", 0.0)) for r in rows) / n,
        unsupported_claim_count=sum(int(r.get("unsupported_claim_count", 0)) for r in rows),
        unsupported_claim_rate=sum(float(r.get("unsupported_claim_rate", 0.0)) for r in rows) / n,
        missing_fact_count=sum(int(r.get("missing_fact_count", 0)) for r in rows),
        noise_chunk_count=sum(int(r.get("noise_chunk_count", 0)) for r in rows),
        top1_context_accuracy=sum(float(r.get("top1_context_accuracy", 0.0)) for r in rows) / n,
        answer_correctness=sum(float(r.get("answer_correctness", 0.0)) for r in rows) / n,
        citation_accuracy=sum(float(r.get("citation_accuracy", 0.0)) for r in rows) / n,
        refusal_accuracy=sum(float(r.get("refusal_accuracy", 0.0)) for r in refusal_rows) / refusal_n if refusal_rows else 0.0,
        refusal_case_count=len(refusal_rows),
        precision_at_returned=sum(float(r.get("precision_at_returned", 0.0)) for r in rows) / n,
        context_precision_at_returned=sum(float(r.get("context_precision_at_returned", 0.0)) for r in rows) / n,
        evidence_noise_rate=sum(float(r.get("evidence_noise_rate", 0.0)) for r in rows) / n,
        fact_recall=sum(float(r.get("fact_recall", 0.0)) for r in rows) / n,
    )
