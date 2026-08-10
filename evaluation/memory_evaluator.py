"""Deterministic evaluation contracts for the complete memory lifecycle.

The scorer is deliberately independent from Redis, ChromaDB, an LLM judge,
and hosted dashboards.  A system runner emits :class:`MemoryEvalObservation`
objects; this module turns them into stable metrics and release gates.  Public
benchmarks and optional DeepEval scores can be attached to the final report,
but they never replace the lifecycle checks implemented here.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple


SCHEMA_VERSION = "videobrief-memory-eval-v1"
SCORER_VERSION = "memory-lifecycle-scorer-v1"


@dataclass(frozen=True)
class MemoryEvalObservation:
    """One evaluated memory scenario after it has run through the system."""

    case_id: str
    category: str
    expected_ids: Tuple[str, ...] = ()
    observed_ids: Tuple[str, ...] = ()
    relevant_ids: Tuple[str, ...] = ()
    retrieved_ids: Tuple[str, ...] = ()
    stale_ids: Tuple[str, ...] = ()
    forbidden_ids: Tuple[str, ...] = ()
    protected_ids: Tuple[str, ...] = ()
    deleted_ids: Tuple[str, ...] = ()
    expected_evicted_ids: Tuple[str, ...] = ()
    observed_evicted_ids: Tuple[str, ...] = ()
    expected_deleted_ids: Tuple[str, ...] = ()
    before_tokens: int = 0
    after_tokens: int = 0
    probe_count: int = 0
    probes_correct_before: int = 0
    probes_correct_after: int = 0
    expected_trigger: Optional[bool] = None
    observed_trigger: Optional[bool] = None
    expected_answer: str = ""
    actual_answer: str = ""
    expected_abstain: Optional[bool] = None
    abstained: Optional[bool] = None
    latency_ms: float = 0.0
    injected_tokens: int = 0
    storage_bytes_before: int = 0
    storage_bytes_after: int = 0
    trace: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "MemoryEvalObservation":
        tuple_fields = {
            "expected_ids", "observed_ids", "relevant_ids", "retrieved_ids",
            "stale_ids", "forbidden_ids", "protected_ids", "deleted_ids",
            "expected_evicted_ids", "observed_evicted_ids", "expected_deleted_ids",
        }
        values = dict(payload)
        for name in tuple_fields:
            values[name] = tuple(str(item) for item in (values.get(name) or ()))
        values["trace"] = dict(values.get("trace") or {})
        return cls(**values)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MetricGate:
    metric: str
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    required: bool = True

    @classmethod
    def from_dict(cls, metric: str, payload: Mapping[str, Any]) -> "MetricGate":
        return cls(
            metric=metric,
            minimum=float(payload["minimum"]) if payload.get("minimum") is not None else None,
            maximum=float(payload["maximum"]) if payload.get("maximum") is not None else None,
            required=bool(payload.get("required", True)),
        )


@dataclass(frozen=True)
class MemoryCaseResult:
    case_id: str
    category: str
    metrics: Dict[str, float]
    passed: bool
    failures: Tuple[str, ...] = ()
    trace: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MemoryEvaluationReport:
    schema_version: str
    scorer_version: str
    version: str
    created_at: str
    dataset_sha256: str
    case_count: int
    category_counts: Dict[str, int]
    metrics: Dict[str, float]
    metric_samples: Dict[str, int]
    gate_results: Dict[str, Dict[str, Any]]
    status: str
    failures: Tuple[str, ...]
    cases: Tuple[MemoryCaseResult, ...]
    external_benchmarks: Dict[str, Any] = field(default_factory=dict)
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


DEFAULT_GATES: Tuple[MetricGate, ...] = (
    # Quality metrics are recorded as baselines in this phase. They are not
    # absolute correctness gates and must not drive retrieval/prompt tuning.
    MetricGate("memory_write_precision", required=False),
    MetricGate("memory_write_recall", required=False),
    MetricGate("recall_at_5", required=False),
    MetricGate("mrr", required=False),
    MetricGate("abstention_accuracy", required=False),
    MetricGate("retrieval_p95_ms", required=False),
    MetricGate("avg_memory_tokens", required=False),
    MetricGate("compression_qa_preservation", required=False),
    # Structural correctness gates.
    MetricGate("update_accuracy", minimum=1.00),
    MetricGate("compression_trigger_accuracy", minimum=1.00),
    MetricGate("eviction_accuracy", minimum=1.00),
    MetricGate("evicted_memory_leakage_rate", maximum=0.00),
    MetricGate("protected_memory_wrong_deletion_rate", maximum=0.00),
    MetricGate("delayed_delete_accuracy", minimum=1.00),
    MetricGate("cross_tenant_leakage_rate", maximum=0.00),
)


def load_gates(path: str | Path) -> Tuple[MetricGate, ...]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload.get("gates")
    if not isinstance(rows, dict):
        raise ValueError("memory eval gate file must contain a gates object")
    return tuple(MetricGate.from_dict(name, rule or {}) for name, rule in rows.items())


def dataset_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class MemoryEvaluator:
    """Aggregate lifecycle observations into deterministic memory metrics."""

    def __init__(self, gates: Sequence[MetricGate] = DEFAULT_GATES) -> None:
        self.gates = tuple(gates)

    def evaluate(
        self,
        observations: Sequence[MemoryEvalObservation],
        *,
        version: str,
        dataset_hash: str,
        external_benchmarks: Optional[Dict[str, Any]] = None,
        trace: Optional[Dict[str, Any]] = None,
    ) -> MemoryEvaluationReport:
        observations = tuple(observations)
        accum = _Accumulator()
        results = tuple(accum.add(item) for item in observations)
        metrics, samples = accum.finish()
        gate_results: Dict[str, Dict[str, Any]] = {}
        failures = []
        for gate in self.gates:
            value = metrics.get(gate.metric)
            passed = value is not None
            reason = ""
            if value is None:
                reason = "metric missing"
            elif gate.minimum is not None and value < gate.minimum:
                passed = False
                reason = f"{value:.6f} < minimum {gate.minimum:.6f}"
            elif gate.maximum is not None and value > gate.maximum:
                passed = False
                reason = f"{value:.6f} > maximum {gate.maximum:.6f}"
            gate_results[gate.metric] = {
                "value": value,
                "minimum": gate.minimum,
                "maximum": gate.maximum,
                "required": gate.required,
                "passed": passed,
                "reason": reason,
            }
            if gate.required and not passed:
                failures.append(f"{gate.metric}: {reason}")

        category_counts: Dict[str, int] = {}
        for item in observations:
            category_counts[item.category] = category_counts.get(item.category, 0) + 1
        return MemoryEvaluationReport(
            schema_version=SCHEMA_VERSION,
            scorer_version=SCORER_VERSION,
            version=str(version),
            created_at=datetime.now(timezone.utc).isoformat(),
            dataset_sha256=str(dataset_hash),
            case_count=len(observations),
            category_counts=category_counts,
            metrics=metrics,
            metric_samples=samples,
            gate_results=gate_results,
            status="passed" if not failures else "failed",
            failures=tuple(failures),
            cases=results,
            external_benchmarks=dict(external_benchmarks or {}),
            trace=dict(trace or {}),
        )

    @staticmethod
    def save(report: MemoryEvaluationReport, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


class _Accumulator:
    def __init__(self) -> None:
        self.write_expected = 0
        self.write_observed = 0
        self.write_true_positive = 0
        self.write_duplicates = 0
        self.recall_values = []
        self.precision_values = []
        self.mrr_values = []
        self.retrieved_total = 0
        self.stale_retrieved = 0
        self.update_values = []
        self.conflict_values = []
        self.answer_values = []
        self.temporal_values = []
        self.abstention_values = []
        self.before_tokens = 0
        self.after_tokens = 0
        self.probe_total = 0
        self.probes_before = 0
        self.probes_after = 0
        self.trigger_values = []
        self.eviction_status_correct = 0
        self.eviction_status_total = 0
        self.evicted_retrieved = 0
        self.eviction_retrieved_total = 0
        self.protected_total = 0
        self.protected_deleted = 0
        self.delayed_delete_correct = 0
        self.delayed_delete_total = 0
        self.forbidden_retrieved = 0
        self.isolation_retrieved = 0
        self.isolation_cases = 0
        self.latencies = []
        self.injected_tokens = []
        self.storage_growth = []

    def add(self, item: MemoryEvalObservation) -> MemoryCaseResult:
        metrics: Dict[str, float] = {}
        failures = []
        expected = set(item.expected_ids)
        observed = list(item.observed_ids)
        observed_set = set(observed)

        if item.category == "write":
            true_positive = len(expected & observed_set)
            precision = _divide(true_positive, len(observed), empty=1.0 if not expected else 0.0)
            recall = _divide(true_positive, len(expected), empty=1.0)
            duplicate_count = max(0, len(observed) - len(observed_set))
            duplicate_rate = _divide(duplicate_count, len(observed), empty=0.0)
            metrics.update(write_precision=precision, write_recall=recall, duplicate_rate=duplicate_rate)
            self.write_expected += len(expected)
            self.write_observed += len(observed)
            self.write_true_positive += true_positive
            self.write_duplicates += duplicate_count

        relevant = set(item.relevant_ids or item.expected_ids)
        if item.retrieved_ids:
            self.retrieved_total += len(item.retrieved_ids)
            self.stale_retrieved += sum(value in set(item.stale_ids) for value in item.retrieved_ids)
        if item.retrieved_ids and relevant:
            top_five = list(item.retrieved_ids[:5])
            recall = _divide(len(relevant & set(top_five)), len(relevant), empty=1.0)
            precision = _divide(sum(1 for value in top_five if value in relevant), 5, empty=0.0)
            reciprocal_rank = 0.0
            for rank, value in enumerate(item.retrieved_ids, start=1):
                if value in relevant:
                    reciprocal_rank = 1.0 / rank
                    break
            metrics.update(recall_at_5=recall, precision_at_5=precision, mrr=reciprocal_rank)
            self.recall_values.append(recall)
            self.precision_values.append(precision)
            self.mrr_values.append(reciprocal_rank)

        if item.category in {"update", "conflict"}:
            current_hit = bool(expected & set(item.retrieved_ids[:5]))
            stale_hit = bool(set(item.stale_ids) & set(item.retrieved_ids[:5]))
            score = float(current_hit and not stale_hit)
            metrics["update_accuracy"] = score
            self.update_values.append(score)
            if item.category == "conflict":
                self.conflict_values.append(score)

        if item.category == "compression":
            self.before_tokens += max(0, item.before_tokens)
            self.after_tokens += max(0, item.after_tokens)
            self.probe_total += max(0, item.probe_count)
            self.probes_before += max(0, item.probes_correct_before)
            self.probes_after += max(0, item.probes_correct_after)
            ratio = _divide(item.after_tokens, item.before_tokens, empty=1.0)
            before_accuracy = _divide(item.probes_correct_before, item.probe_count, empty=1.0)
            after_accuracy = _divide(item.probes_correct_after, item.probe_count, empty=1.0)
            preservation = _divide(after_accuracy, before_accuracy, empty=1.0)
            metrics.update(
                compression_ratio=ratio,
                token_reduction=max(0.0, 1.0 - ratio),
                compression_qa_preservation=min(1.0, preservation),
            )

        if item.expected_trigger is not None and item.observed_trigger is not None:
            trigger_score = float(item.expected_trigger == item.observed_trigger)
            metrics["compression_trigger_accuracy"] = trigger_score
            self.trigger_values.append(trigger_score)

        if item.category == "eviction":
            expected_evicted = set(item.expected_evicted_ids)
            observed_evicted = set(item.observed_evicted_ids)
            protected = set(item.protected_ids)
            deleted = set(item.deleted_ids)
            universe = expected_evicted | protected
            correct = sum((value in expected_evicted) == (value in observed_evicted) for value in universe)
            self.eviction_status_correct += correct
            self.eviction_status_total += len(universe)
            self.evicted_retrieved += sum(value in expected_evicted for value in item.retrieved_ids)
            self.eviction_retrieved_total += len(item.retrieved_ids)
            self.protected_total += len(protected)
            self.protected_deleted += len(protected & deleted)
            expected_deleted = set(item.expected_deleted_ids)
            delete_universe = expected_deleted | deleted | protected | expected_evicted
            delete_correct = sum((value in expected_deleted) == (value in deleted) for value in delete_universe)
            self.delayed_delete_correct += delete_correct
            self.delayed_delete_total += len(delete_universe)
            metrics.update(
                eviction_accuracy=_divide(correct, len(universe), empty=1.0),
                evicted_memory_leakage_rate=_divide(
                    sum(value in expected_evicted for value in item.retrieved_ids),
                    len(item.retrieved_ids),
                    empty=0.0,
                ),
                protected_memory_survival_rate=1.0 - _divide(len(protected & deleted), len(protected), empty=0.0),
                protected_memory_wrong_deletion_rate=_divide(len(protected & deleted), len(protected), empty=0.0),
                delayed_delete_accuracy=_divide(delete_correct, len(delete_universe), empty=1.0),
            )

        if item.category == "isolation":
            forbidden = set(item.forbidden_ids)
            leaked = sum(value in forbidden for value in item.retrieved_ids)
            self.forbidden_retrieved += leaked
            self.isolation_retrieved += len(item.retrieved_ids)
            self.isolation_cases += 1
            metrics["cross_tenant_leakage_rate"] = _divide(leaked, len(item.retrieved_ids), empty=0.0)

        if item.expected_abstain is not None and item.abstained is not None:
            score = float(item.expected_abstain == item.abstained)
            metrics["abstention_accuracy"] = score
            self.abstention_values.append(score)

        if item.expected_answer:
            score = float(_answer_matches(item.expected_answer, item.actual_answer))
            metrics["memory_qa_accuracy"] = score
            self.answer_values.append(score)
            if item.category == "temporal":
                self.temporal_values.append(score)

        if item.latency_ms > 0:
            self.latencies.append(float(item.latency_ms))
        if item.injected_tokens > 0:
            self.injected_tokens.append(int(item.injected_tokens))
        if item.storage_bytes_before or item.storage_bytes_after:
            self.storage_growth.append(item.storage_bytes_after - item.storage_bytes_before)

        required_minimums = {
            "write_precision": 1.0,
            "write_recall": 1.0,
            "recall_at_5": 1.0,
            "update_accuracy": 1.0,
            "memory_qa_accuracy": 1.0,
            "compression_qa_preservation": 0.9,
            "compression_trigger_accuracy": 1.0,
            "eviction_accuracy": 1.0,
            "protected_memory_survival_rate": 1.0,
            "delayed_delete_accuracy": 1.0,
            "abstention_accuracy": 1.0,
        }
        maximums = {
            "evicted_memory_leakage_rate": 0.0,
            "protected_memory_wrong_deletion_rate": 0.0,
            "cross_tenant_leakage_rate": 0.0,
        }
        for name, threshold in required_minimums.items():
            if name in metrics and metrics[name] < threshold:
                failures.append(f"{name}={metrics[name]:.6f} < {threshold:.6f}")
        for name, threshold in maximums.items():
            if name in metrics and metrics[name] > threshold:
                failures.append(f"{name}={metrics[name]:.6f} > {threshold:.6f}")
        passed = not failures
        return MemoryCaseResult(
            case_id=item.case_id,
            category=item.category,
            metrics={key: round(value, 6) for key, value in metrics.items()},
            passed=passed,
            failures=tuple(failures),
            trace=dict(item.trace),
        )

    def finish(self) -> Tuple[Dict[str, float], Dict[str, int]]:
        metrics: Dict[str, float] = {}
        samples: Dict[str, int] = {}

        def set_metric(name: str, value: float, count: int) -> None:
            metrics[name] = round(float(value), 6)
            samples[name] = int(count)

        if self.write_expected or self.write_observed:
            set_metric("memory_write_precision", _divide(self.write_true_positive, self.write_observed, empty=1.0), self.write_observed)
            set_metric("memory_write_recall", _divide(self.write_true_positive, self.write_expected, empty=1.0), self.write_expected)
            set_metric("duplicate_rate", _divide(self.write_duplicates, self.write_observed, empty=0.0), self.write_observed)
        if self.recall_values:
            set_metric("recall_at_5", statistics.fmean(self.recall_values), len(self.recall_values))
            set_metric("precision_at_5", statistics.fmean(self.precision_values), len(self.precision_values))
            set_metric("mrr", statistics.fmean(self.mrr_values), len(self.mrr_values))
        if self.retrieved_total:
            set_metric("stale_memory_rate", self.stale_retrieved / self.retrieved_total, self.retrieved_total)
            set_metric("old_memory_suppression_rate", 1.0 - (self.stale_retrieved / self.retrieved_total), self.retrieved_total)
        if self.update_values:
            set_metric("update_accuracy", statistics.fmean(self.update_values), len(self.update_values))
        if self.conflict_values:
            set_metric("conflict_resolution_accuracy", statistics.fmean(self.conflict_values), len(self.conflict_values))
        if self.answer_values:
            set_metric("memory_qa_accuracy", statistics.fmean(self.answer_values), len(self.answer_values))
        if self.temporal_values:
            set_metric("temporal_qa_accuracy", statistics.fmean(self.temporal_values), len(self.temporal_values))
        if self.abstention_values:
            set_metric("abstention_accuracy", statistics.fmean(self.abstention_values), len(self.abstention_values))
        if self.before_tokens:
            ratio = self.after_tokens / self.before_tokens
            set_metric("compression_ratio", ratio, self.before_tokens)
            set_metric("token_reduction", max(0.0, 1.0 - ratio), self.before_tokens)
        if self.probe_total:
            before_accuracy = self.probes_before / self.probe_total
            after_accuracy = self.probes_after / self.probe_total
            set_metric("compression_qa_preservation", min(1.0, _divide(after_accuracy, before_accuracy, empty=1.0)), self.probe_total)
        if self.trigger_values:
            set_metric("compression_trigger_accuracy", statistics.fmean(self.trigger_values), len(self.trigger_values))
        if self.eviction_status_total:
            set_metric("eviction_accuracy", self.eviction_status_correct / self.eviction_status_total, self.eviction_status_total)
        if self.eviction_status_total:
            set_metric("evicted_memory_leakage_rate", _divide(self.evicted_retrieved, self.eviction_retrieved_total, empty=0.0), self.eviction_retrieved_total)
            set_metric("protected_memory_survival_rate", 1.0 - _divide(self.protected_deleted, self.protected_total, empty=0.0), self.protected_total)
            set_metric("protected_memory_wrong_deletion_rate", _divide(self.protected_deleted, self.protected_total, empty=0.0), self.protected_total)
            set_metric("delayed_delete_accuracy", _divide(self.delayed_delete_correct, self.delayed_delete_total, empty=1.0), self.delayed_delete_total)
        if self.isolation_retrieved:
            set_metric("cross_tenant_leakage_rate", self.forbidden_retrieved / self.isolation_retrieved, self.isolation_retrieved)
        elif self.isolation_cases:
            # Isolation cases with an empty result still prove zero leakage.
            set_metric("cross_tenant_leakage_rate", 0.0, 0)
        if self.latencies:
            set_metric("retrieval_p95_ms", _percentile(self.latencies, 0.95), len(self.latencies))
        if self.injected_tokens:
            set_metric("avg_memory_tokens", statistics.fmean(self.injected_tokens), len(self.injected_tokens))
        if self.storage_growth:
            set_metric("storage_growth_bytes", sum(self.storage_growth), len(self.storage_growth))
        return metrics, samples


def _divide(numerator: float, denominator: float, *, empty: float) -> float:
    return float(numerator) / float(denominator) if denominator else float(empty)


def _answer_matches(expected: str, actual: str) -> bool:
    def normalize(value: str) -> str:
        return "".join(str(value).strip().lower().split())

    expected_norm = normalize(expected)
    actual_norm = normalize(actual)
    return bool(expected_norm) and expected_norm in actual_norm


def _percentile(values: Iterable[float], percentile: float) -> float:
    rows = sorted(float(value) for value in values)
    if not rows:
        return 0.0
    index = max(0, min(len(rows) - 1, math.ceil(percentile * len(rows)) - 1))
    return rows[index]
