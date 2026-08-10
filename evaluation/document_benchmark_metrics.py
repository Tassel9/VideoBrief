from __future__ import annotations

import math
import random
import re
import statistics
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from evaluation.document_benchmark_models import DocumentBenchmarkCase, EvidenceRef


@dataclass(frozen=True)
class MetricValue:
    value: Optional[float]
    numerator: float = 0.0
    denominator: int = 0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["status"] = "measured" if self.value is not None else "not_applicable"
        return payload


@dataclass(frozen=True)
class BenchmarkObservation:
    case_id: str
    status: str
    answer: str = ""
    abstained: bool = False
    retrieved: Sequence[Dict[str, Any]] = field(default_factory=tuple)
    citations: Sequence[Dict[str, Any]] = field(default_factory=tuple)
    parse_success: bool = True
    parse_metrics: Dict[str, Optional[float]] = field(default_factory=dict)
    semantic_judge: Dict[str, Optional[float]] = field(default_factory=dict)
    ragas: Dict[str, Any] = field(default_factory=dict)
    human_review: Dict[str, Optional[float]] = field(default_factory=dict)
    latency_ms: Optional[float] = None
    parse_latency_ms: Optional[float] = None
    token_count: Optional[int] = None
    cost: Optional[float] = None
    index_bytes: Optional[int] = None
    error_code: str = ""
    error_message: str = ""
    failure_stage: str = ""
    scope_leakage: bool = False
    uploaded_doc_id: str = ""
    uploaded_media_id: str = ""
    conv_id: str = ""
    evaluated_stages: Sequence[str] = ("parse", "retrieval", "answer", "citation")
    answerability: str = ""
    retrieval_top_k: Optional[int] = None
    retrieval_candidate_k: Optional[int] = None
    retrieval_trace: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateResult:
    name: str
    passed: bool
    actual: Optional[float]
    operator: str
    threshold: float
    hard: bool = True
    reason: str = ""
    status: str = field(init=False)

    def __post_init__(self) -> None:
        if self.actual is None:
            status = "invalid" if self.hard else "not_applicable"
        else:
            status = "passed" if self.passed else "failed"
        object.__setattr__(self, "status", status)


MODALITY_GATES = {
    "pdf_native": {"ingest_success": 0.98},
    "docx": {"ingest_success": 0.98},
    "xlsx": {"ingest_success": 0.98},
    "pdf_scan": {"ingest_success": 0.95},
    "photo": {"ingest_success": 0.95},
}
COMMON_GATES = {
    "recall_at_5": 0.97,
    "context_recall_at_5": 0.93,
    "hit_at_1": 0.85,
    "mrr_at_5": 0.90,
    "precision_at_returned": 0.60,
    "context_precision_at_returned": 0.60,
    "answer_accuracy": 0.85,
    "citation_locator_accuracy": 0.90,
    "refusal_accuracy": 0.90,
    "semantic_faithfulness": 0.95,
}
DATASET_METRIC_CONTRACTS = {
    "OfficeComprehensionBenchmark": {
        "ingest_success",
        "semantic_answer_accuracy",
        "semantic_faithfulness",
    },
    "DocFlow-Paired-Bench": {
        "ingest_success",
        *COMMON_GATES.keys(),
    },
}
LEGACY_RSE00_GATES = {
    "recall_at_5": 0.97,
    "precision_at_5": 0.35,
    "context_precision_at_5": 0.40,
}


EVIDENCE_COMPLEXITIES = ("single_chunk", "multi_chunk", "cross_section", "no_answer")
RETRIEVAL_CUTOFFS = (3, 5, 10, 20)


def evidence_complexity(case: DocumentBenchmarkCase) -> str:
    """Classify evidence shape without pretending file length implies query difficulty."""
    explicit = str((case.metadata or {}).get("evidence_complexity") or "").strip().lower()
    if explicit in EVIDENCE_COMPLEXITIES:
        return explicit
    tags = {str(tag).strip().lower() for tag in case.tags}
    if case.no_answer:
        return "no_answer"
    if "cross_section" in tags or "cross_chapter" in tags:
        return "cross_section"
    if "multi_evidence" in tags or "multi_chunk" in tags or len(case.evidence_refs) > 1:
        return "multi_chunk"
    return "single_chunk"


def evidence_complexity_audit(cases: Sequence[DocumentBenchmarkCase]) -> Dict[str, Any]:
    counts = {name: 0 for name in EVIDENCE_COMPLEXITIES}
    evidence_counts: List[int] = []
    for case in cases:
        counts[evidence_complexity(case)] += 1
        evidence_counts.append(len(case.evidence_refs))
    warnings: List[str] = []
    if counts["cross_section"] == 0:
        warnings.append("no_cross_section_cases")
    if not any(count >= 3 for count in evidence_counts):
        warnings.append("no_case_with_three_or_more_gold_evidence_refs")
    return {
        "counts": counts,
        "max_gold_evidence_refs": max(evidence_counts, default=0),
        "warnings": warnings,
        "supports_top_k_selection_claim": not warnings,
    }


def score_case(case: DocumentBenchmarkCase, observation: BenchmarkObservation, k: int = 5) -> Dict[str, MetricValue]:
    requested_k = max(int(observation.retrieval_top_k or k), 1)
    expected = list(case.expected_source_ids)
    returned_items = list(observation.retrieved[:requested_k])
    retrieved = _unique_source_ids(returned_items)
    # A file-level expected_source_id alone is not a retrieval relevance label:
    # every chunk from that one file would otherwise score as a false 1.0.
    retrieval_applicable = bool(expected) and bool(case.evidence_refs or case.gold_facts) and not case.no_answer
    answer_accuracy = _answer_accuracy(case, observation)
    metrics = {
        "ingest_success": _metric(1.0 if observation.parse_success else 0.0),
        "recall_at_5": _retrieval_recall(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "precision_at_5": _retrieval_precision(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "legacy_precision_at_5": _legacy_precision_at_5(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "precision_at_returned": _retrieval_precision(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "hit_at_1": _metric(float(bool(retrieved and retrieved[0] in set(expected)))) if retrieval_applicable else _na("no gold sources"),
        "mrr_at_5": _mrr(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "ndcg_at_5": _ndcg(expected, retrieved) if retrieval_applicable else _na("no gold sources"),
        "context_recall_at_5": _context_recall(case.gold_facts, observation.retrieved[:k]),
        "context_precision_at_5": _context_precision(case.gold_facts, observation.retrieved[:k]),
        "context_precision_at_returned": _context_precision(case.gold_facts, returned_items),
        "evidence_noise_rate": _evidence_noise_rate(case.gold_facts, returned_items),
        "answer_accuracy": answer_accuracy,
        "semantic_answer_accuracy": _optional_metric(
            observation.semantic_judge.get("score"), "semantic judge not run"
        ),
        "exact_match": _exact_match(case.gold_answers, observation.answer) if not case.no_answer and case.answer_type != "rubric" else _na("rubric or refusal case"),
        "token_f1": _token_f1(case.gold_answers, observation.answer) if not case.no_answer and case.answer_type != "rubric" else _na("rubric or refusal case"),
        "anls": _anls(case.gold_answers, observation.answer) if not case.no_answer and case.answer_type != "rubric" else _na("rubric or refusal case"),
        "numeric_accuracy": _numeric_accuracy(case, observation.answer),
        # Refusal accuracy measures the answer behavior.  Retrieval-layer
        # answerability remains observable, but must not override a correct
        # refusal when the evidence classifier is incomplete.
        "refusal_accuracy": _metric(float(
            observation.abstained or looks_like_refusal(observation.answer)
        )) if case.no_answer else _na("answerable case"),
        "citation_coverage": _citation_coverage(case, observation),
        "citation_locator_accuracy": _citation_locator_accuracy(case.evidence_refs, observation.citations),
        "semantic_faithfulness": _optional_metric(observation.semantic_judge.get("faithfulness"), "semantic judge not run"),
        "ragas_faithfulness": _optional_metric(
            observation.ragas.get("faithfulness"), "Ragas metric not run"
        ),
        "ragas_context_precision": _optional_metric(
            observation.ragas.get("context_precision"), "Ragas metric not run"
        ),
        "ragas_context_recall": _optional_metric(
            observation.ragas.get("context_recall"), "Ragas metric not run"
        ),
        "ragas_factual_correctness": _optional_metric(
            observation.ragas.get("factual_correctness"), "Ragas metric not run"
        ),
        "human_accuracy": _optional_metric(observation.human_review.get("accuracy"), "human review not run"),
        "scope_leakage": _metric(1.0 if observation.scope_leakage else 0.0),
    }
    for cutoff in RETRIEVAL_CUTOFFS:
        names = (
            f"recall_at_{cutoff}",
            f"precision_at_{cutoff}",
            f"context_recall_at_{cutoff}",
            f"context_precision_at_{cutoff}",
        )
        if cutoff > requested_k:
            for name in names:
                metrics[name] = _na(f"requested top_k={requested_k}")
            continue
        cutoff_items = returned_items[:cutoff]
        cutoff_sources = _unique_source_ids(cutoff_items)
        metrics[names[0]] = _retrieval_recall(expected, cutoff_sources) if retrieval_applicable else _na("no gold sources")
        metrics[names[1]] = _retrieval_precision(expected, cutoff_sources) if retrieval_applicable else _na("no gold sources")
        metrics[names[2]] = _context_recall(case.gold_facts, cutoff_items)
        metrics[names[3]] = _context_precision(case.gold_facts, cutoff_items)
    metrics["recall_at_requested_k"] = _retrieval_recall(expected, retrieved) if retrieval_applicable else _na("no gold sources")
    metrics["precision_at_requested_k"] = _retrieval_precision(expected, retrieved) if retrieval_applicable else _na("no gold sources")
    metrics["context_recall_at_requested_k"] = _context_recall(case.gold_facts, returned_items)
    metrics["context_precision_at_requested_k"] = _context_precision(case.gold_facts, returned_items)
    for name, value in observation.parse_metrics.items():
        metrics[f"parse_{name}"] = _optional_metric(value, "parse metric not applicable")
    stages = set(observation.evaluated_stages)
    if "retrieval" not in stages:
        for name in (
            "recall_at_5", "precision_at_5", "legacy_precision_at_5", "precision_at_returned",
            "hit_at_1", "mrr_at_5", "ndcg_at_5", "context_recall_at_5",
            "context_precision_at_5", "context_precision_at_returned", "evidence_noise_rate",
            "recall_at_requested_k", "precision_at_requested_k",
            "context_recall_at_requested_k", "context_precision_at_requested_k",
            *(f"{prefix}_at_{cutoff}" for cutoff in RETRIEVAL_CUTOFFS for prefix in (
                "recall", "precision", "context_recall", "context_precision"
            )),
        ):
            metrics[name] = _na("retrieval stage not run")
    if "answer" not in stages:
        for name in ("answer_accuracy", "semantic_answer_accuracy", "exact_match", "token_f1", "anls", "numeric_accuracy", "refusal_accuracy"):
            metrics[name] = _na("answer stage not run")
    if "citation" not in stages:
        for name in ("citation_coverage", "citation_locator_accuracy"):
            metrics[name] = _na("citation stage not run")
    return metrics


def _unique_source_ids(items: Sequence[Dict[str, Any]]) -> List[str]:
    return list(dict.fromkeys(value for value in (_source_id(item) for item in items) if value))


def aggregate_scores(rows: Iterable[Dict[str, MetricValue]]) -> Dict[str, MetricValue]:
    grouped: Dict[str, List[MetricValue]] = {}
    for row in rows:
        for name, value in row.items():
            grouped.setdefault(name, []).append(value)
    result: Dict[str, MetricValue] = {}
    for name, values in grouped.items():
        applicable = [item.value for item in values if item.value is not None]
        if not applicable:
            result[name] = _na("no applicable cases")
        else:
            result[name] = MetricValue(
                value=sum(applicable) / len(applicable),
                numerator=sum(applicable),
                denominator=len(applicable),
            )
    return result


def percentile(values: Iterable[Optional[float]], percentile_value: float) -> MetricValue:
    clean = sorted(float(value) for value in values if value is not None)
    if not clean:
        return _na("no observations")
    rank = max(min(percentile_value, 100.0), 0.0) / 100.0 * (len(clean) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    value = clean[lower] if lower == upper else clean[lower] + (clean[upper] - clean[lower]) * (rank - lower)
    return MetricValue(value=value, numerator=value, denominator=len(clean))


def evaluate_release_gates(
    modality_metrics: Dict[str, Dict[str, MetricValue]],
    *,
    scan_answer_drop: Optional[float] = None,
    photo_answer_drop: Optional[float] = None,
    silent_empty_parses: int = 0,
    partition_leaks: int = 0,
    scope_leaks: int = 0,
    applicable_metrics: Optional[set[str]] = None,
) -> List[GateResult]:
    gates: List[GateResult] = []
    for modality, metrics in modality_metrics.items():
        ingest_threshold = MODALITY_GATES.get(modality, {}).get("ingest_success")
        if ingest_threshold is not None:
            gates.append(_minimum_gate(f"{modality}.ingest_success", metrics.get("ingest_success"), ingest_threshold))
        for name, threshold in COMMON_GATES.items():
            contract_names = {name}
            if name == "answer_accuracy":
                contract_names.add("semantic_answer_accuracy")
            if applicable_metrics is not None and contract_names.isdisjoint(applicable_metrics):
                gates.append(GateResult(
                    f"{modality}.{name}",
                    False,
                    None,
                    ">=",
                    threshold,
                    hard=False,
                    reason="not applicable for dataset metric contract",
                ))
                continue
            if name == "answer_accuracy":
                deterministic = metrics.get(name)
                semantic = metrics.get("semantic_answer_accuracy")
                if (
                    applicable_metrics is not None
                    and "semantic_answer_accuracy" in applicable_metrics
                    and "answer_accuracy" not in applicable_metrics
                ):
                    gates.append(_minimum_gate(f"{modality}.semantic_answer_accuracy", semantic, threshold))
                    continue
                if (deterministic is None or deterministic.value is None) and semantic is not None:
                    gates.append(_minimum_gate(f"{modality}.semantic_answer_accuracy", semantic, threshold))
                    continue
            metric = metrics.get(name)
            if (
                name == "citation_locator_accuracy"
                and metric is not None
                and metric.value is None
                and metric.denominator == 0
            ):
                gates.append(GateResult(
                    f"{modality}.{name}",
                    False,
                    None,
                    ">=",
                    threshold,
                    hard=False,
                    reason="no gold locator annotations for this modality",
                ))
                continue
            gates.append(_minimum_gate(f"{modality}.{name}", metric, threshold))
        if applicable_metrics is None or "context_precision_at_returned" in applicable_metrics:
            gates.append(_maximum_gate(
                f"{modality}.evidence_noise_rate",
                (metrics.get("evidence_noise_rate") or MetricValue(None)).value,
                0.40,
            ))
    gates.extend([
        _maximum_gate("pdf_scan.answer_drop", scan_answer_drop, 0.10),
        _maximum_gate("photo.answer_drop", photo_answer_drop, 0.15),
        _maximum_gate("scope_leakage", float(scope_leaks), 0.0),
        _maximum_gate("silent_empty_parse", float(silent_empty_parses), 0.0),
        _maximum_gate("partition_leakage", float(partition_leaks), 0.0),
    ])
    return gates


def metric_contract_for_datasets(datasets: Iterable[str]) -> set[str]:
    """Return the explicit release metric contract for a dataset collection."""
    names = {str(name) for name in datasets if str(name)}
    if not names:
        return set()
    contract: set[str] = set()
    unknown = False
    for name in names:
        configured = DATASET_METRIC_CONTRACTS.get(name)
        if configured is None:
            unknown = True
            continue
        contract.update(configured)
    if unknown:
        contract.update({"ingest_success", "semantic_answer_accuracy", "semantic_faithfulness"})
    return contract


def evaluate_candidate_gates(
    control_scores: Sequence[float],
    candidate_scores: Sequence[float],
    *,
    per_modality_deltas: Dict[str, float],
    control_p95_ms: Optional[float],
    candidate_p95_ms: Optional[float],
    control_cost: Optional[float],
    candidate_cost: Optional[float],
    seed: int = 20260714,
) -> List[GateResult]:
    mean_delta, lower, _ = paired_bootstrap_ci(control_scores, candidate_scores, seed=seed)
    gates = [
        GateResult("candidate.macro_improvement", mean_delta >= 0.02, mean_delta, ">=", 0.02),
        GateResult("candidate.bootstrap_ci_lower", lower > 0.0, lower, ">", 0.0),
    ]
    for modality, delta in sorted(per_modality_deltas.items()):
        gates.append(GateResult(f"candidate.{modality}.regression", delta >= -0.02, delta, ">=", -0.02))
    gates.append(_ratio_growth_gate("candidate.query_p95_growth", control_p95_ms, candidate_p95_ms, 0.20))
    gates.append(_ratio_growth_gate("candidate.case_cost_growth", control_cost, candidate_cost, 0.20))
    return gates


def paired_bootstrap_ci(
    control_scores: Sequence[float],
    candidate_scores: Sequence[float],
    *,
    iterations: int = 5000,
    seed: int = 20260714,
) -> Tuple[float, float, float]:
    if len(control_scores) != len(candidate_scores) or not control_scores:
        raise ValueError("paired bootstrap requires non-empty equal-length score vectors")
    deltas = [float(candidate) - float(control) for control, candidate in zip(control_scores, candidate_scores)]
    rng = random.Random(seed)
    means = []
    for _ in range(iterations):
        means.append(statistics.fmean(deltas[rng.randrange(len(deltas))] for _ in deltas))
    means.sort()
    lower = means[int(0.025 * (len(means) - 1))]
    upper = means[int(0.975 * (len(means) - 1))]
    return statistics.fmean(deltas), lower, upper


def _answer_accuracy(case: DocumentBenchmarkCase, observation: BenchmarkObservation) -> MetricValue:
    refused = bool(observation.abstained or looks_like_refusal(observation.answer))
    if case.no_answer:
        return _metric(float(refused))
    if case.answer_type == "rubric":
        return _na("rubric requires semantic judge")
    # A refusal/negation is not a correct answer merely because its explanation
    # repeats every gold token (for example, "无法确认 A 对应 B").
    if refused:
        return _metric(0.0)
    if case.answer_type == "number":
        return _numeric_accuracy(case, observation.answer)
    normalized_answer = _normalize(observation.answer)
    if any(_normalize(gold) and _normalize(gold) in normalized_answer for gold in case.gold_answers):
        return _metric(1.0)
    fact_values = [_normalize(_fact_value(fact)) for fact in case.gold_facts]
    if fact_values:
        return _metric(float(all(value and value in normalized_answer for value in fact_values)))
    return _anls(case.gold_answers, observation.answer)


def _source_id(item: Dict[str, Any]) -> str:
    explicit = str(item.get("source_id") or "").strip()
    if explicit:
        return explicit
    doc_id = str(item.get("doc_id") or "").strip()
    chunk = item.get("chunk", item.get("chunk_id"))
    if doc_id and chunk not in (None, ""):
        return f"doc:{doc_id}:{chunk}"
    return f"doc:{doc_id}" if doc_id else ""


def _retrieval_recall(expected: Sequence[str], retrieved: Sequence[str]) -> MetricValue:
    expected_set = set(expected)
    hits = len(expected_set.intersection(retrieved))
    return MetricValue(hits / len(expected_set), hits, len(expected_set))


def _retrieval_precision(expected: Sequence[str], retrieved: Sequence[str]) -> MetricValue:
    if not retrieved:
        return MetricValue(0.0, 0.0, 0)
    hits = sum(value in set(expected) for value in retrieved)
    return MetricValue(hits / len(retrieved), hits, len(retrieved))


def _legacy_precision_at_5(expected: Sequence[str], retrieved: Sequence[str]) -> MetricValue:
    hits = sum(value in set(expected) for value in retrieved[:5])
    return MetricValue(hits / 5.0, hits, 5)


def _mrr(expected: Sequence[str], retrieved: Sequence[str]) -> MetricValue:
    expected_set = set(expected)
    for rank, value in enumerate(retrieved, start=1):
        if value in expected_set:
            return _metric(1.0 / rank)
    return _metric(0.0)


def _ndcg(expected: Sequence[str], retrieved: Sequence[str]) -> MetricValue:
    expected_set = set(expected)
    dcg = sum((1.0 / math.log2(rank + 1)) for rank, value in enumerate(retrieved, start=1) if value in expected_set)
    ideal_hits = min(len(expected_set), len(retrieved))
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return _metric(dcg / ideal if ideal else 0.0)


def _context_recall(facts: Sequence[str], retrieved: Sequence[Dict[str, Any]]) -> MetricValue:
    if not facts:
        return _na("no gold facts")
    context = " ".join(str(item.get("content") or item.get("content_preview") or "") for item in retrieved).lower()
    hits = sum(_fact_value(fact).lower() in context for fact in facts)
    return MetricValue(hits / len(facts), hits, len(facts))


def _context_precision(facts: Sequence[str], retrieved: Sequence[Dict[str, Any]]) -> MetricValue:
    if not facts:
        return _na("no gold facts")
    if not retrieved:
        return MetricValue(0.0, 0.0, 0)
    relevant = 0
    values = [_fact_value(fact).lower() for fact in facts]
    for item in retrieved:
        content = str(item.get("content") or item.get("content_preview") or "").lower()
        relevant += any(value in content for value in values)
    return MetricValue(relevant / len(retrieved), relevant, len(retrieved))


def _evidence_noise_rate(facts: Sequence[str], retrieved: Sequence[Dict[str, Any]]) -> MetricValue:
    precision = _context_precision(facts, retrieved)
    if precision.value is None:
        return precision
    return MetricValue(1.0 - precision.value, precision.denominator - precision.numerator, precision.denominator)


def _citation_coverage(case: DocumentBenchmarkCase, observation: BenchmarkObservation) -> MetricValue:
    if case.no_answer:
        return _na("refusal case")
    if not case.expected_source_ids:
        return _na("no gold sources")
    cited = {_source_id(item) for item in observation.citations}
    hits = len(set(case.expected_source_ids).intersection(cited))
    return MetricValue(hits / len(set(case.expected_source_ids)), hits, len(set(case.expected_source_ids)))


def _citation_locator_accuracy(expected: Sequence[EvidenceRef], citations: Sequence[Dict[str, Any]]) -> MetricValue:
    located = [reference for reference in expected if _has_locator(reference)]
    if not located:
        return _na("no gold locators")
    hits = 0
    for reference in located:
        if any(_locator_matches(reference, citation) for citation in citations):
            hits += 1
    return MetricValue(hits / len(located), hits, len(located))


def _has_locator(reference: EvidenceRef) -> bool:
    return any((
        reference.page_number is not None,
        reference.paragraph_index is not None,
        bool(reference.sheet_name),
        bool(reference.cell_range),
        bool(reference.block_id),
        reference.bbox is not None,
    ))


def _locator_matches(reference: EvidenceRef, citation: Dict[str, Any]) -> bool:
    if _source_id(citation) != reference.source_id:
        return False
    locator = citation.get("locator") if isinstance(citation.get("locator"), dict) else citation
    comparisons = {
        "page_number": reference.page_number,
        "paragraph_index": reference.paragraph_index,
        "sheet_name": reference.sheet_name,
        "cell_range": reference.cell_range,
        "block_id": reference.block_id,
    }
    return all(expected is None or locator.get(name) == expected for name, expected in comparisons.items())


def _exact_match(gold_answers: Sequence[str], answer: str) -> MetricValue:
    normalized = _normalize(answer)
    return _metric(float(any(normalized == _normalize(gold) for gold in gold_answers)))


def _token_f1(gold_answers: Sequence[str], answer: str) -> MetricValue:
    prediction = _tokens(answer)
    best = 0.0
    for gold in gold_answers:
        expected = _tokens(gold)
        if not prediction or not expected:
            score = float(prediction == expected)
        else:
            overlap = sum(min(prediction.count(token), expected.count(token)) for token in set(prediction))
            precision = overlap / len(prediction)
            recall = overlap / len(expected)
            score = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        best = max(best, score)
    return _metric(best)


def _anls(gold_answers: Sequence[str], answer: str) -> MetricValue:
    prediction = _normalize(answer)
    best = 0.0
    for gold in gold_answers:
        expected = _normalize(gold)
        distance = _levenshtein(prediction, expected)
        similarity = 1.0 - distance / max(len(prediction), len(expected), 1)
        best = max(best, similarity if similarity >= 0.5 else 0.0)
    return _metric(best)


def _numeric_accuracy(case: DocumentBenchmarkCase, answer: str) -> MetricValue:
    if case.answer_type != "number":
        return _na("non-numeric case")
    predicted = _numbers(answer)
    gold = [number for value in case.gold_answers for number in _numbers(value)]
    if not predicted or not gold:
        return _metric(0.0)
    tolerance = float(case.numeric_tolerance or 0.0)
    return _metric(float(any(abs(left - right) <= tolerance for left in predicted for right in gold)))


def _normalize(value: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(value).lower(), flags=re.UNICODE)


def _tokens(value: str) -> List[str]:
    clean = str(value).lower()
    latin = re.findall(r"[a-z0-9]+", clean)
    chinese = re.findall(r"[\u4e00-\u9fff]", clean)
    return latin + chinese


def _numbers(value: str) -> List[float]:
    return [float(match.replace(",", "")) for match in re.findall(r"[-+]?\d[\d,]*(?:\.\d+)?", str(value))]


def _levenshtein(left: str, right: str) -> int:
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for left_index, left_char in enumerate(left, start=1):
        current = [left_index]
        for right_index, right_char in enumerate(right, start=1):
            current.append(min(current[-1] + 1, previous[right_index] + 1, previous[right_index - 1] + (left_char != right_char)))
        previous = current
    return previous[-1]


def looks_like_refusal(answer: str) -> bool:
    text = str(answer).lower()
    markers = (
        "无法确定",
        "无法确认",
        "无法确证",
        "无法回答",
        "无法推断",
        "无法给出",
        "无法建立对应",
        "不能确定",
        "不能确认",
        "不能推断",
        "不能建立对应",
        "不得推断",
        "信息不足",
        "证据不足",
        "证据不充分",
        "存在冲突",
        "重复执行模式",
        "内部重复执行保护",
        "已提前终止",
        "没有唯一",
        "不存在唯一",
        "没有单一",
        "不存在单一",
        "并非单一",
        "无唯一",
        "存在两个状态",
        "存在多个状态",
        "cannot determine",
        "insufficient",
        "conflict",
        "no answer",
    )
    if any(marker in text for marker in markers):
        return True
    patterns = (
        r"无法(?:直接|可靠地?|确切地?)?(?:确认|确证|确定|回答|推断|给出)",
        r"证据(?:不足|不充分).*?(?:回答|确认|确证|建立|支持)",
        r"不能.*?(?:确认|确定|推断|建立.*?(?:对应|关系))",
        r"存在(?:两个|多个|不止一个).*?状态",
        r"cannot\s+(?:confirm|verify|determine|answer|infer)",
    )
    return any(re.search(pattern, text) for pattern in patterns)


# Backward-compatible private alias for existing imports/tests.
_looks_like_refusal = looks_like_refusal


def _fact_value(fact: str) -> str:
    return str(fact).split("=", 1)[-1].strip()


def _metric(value: float) -> MetricValue:
    return MetricValue(float(value), float(value), 1)


def _optional_metric(value: Optional[float], reason: str) -> MetricValue:
    return _na(reason) if value is None else _metric(float(value))


def _na(reason: str) -> MetricValue:
    return MetricValue(None, 0.0, 0, reason)


def _minimum_gate(name: str, metric: Optional[MetricValue], threshold: float) -> GateResult:
    actual = metric.value if metric is not None else None
    return GateResult(name, actual is not None and actual >= threshold, actual, ">=", threshold, reason="N/A" if actual is None else "")


def _maximum_gate(name: str, actual: Optional[float], threshold: float) -> GateResult:
    return GateResult(name, actual is not None and actual <= threshold, actual, "<=", threshold, reason="N/A" if actual is None else "")


def _ratio_growth_gate(name: str, control: Optional[float], candidate: Optional[float], threshold: float) -> GateResult:
    if control is None or candidate is None or control <= 0:
        return GateResult(name, False, None, "<=", threshold, reason="N/A")
    growth = candidate / control - 1.0
    return GateResult(name, growth <= threshold, growth, "<=", threshold)
