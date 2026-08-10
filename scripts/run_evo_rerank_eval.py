#!/usr/bin/env python3
"""Run an Evo rerank candidate against a frozen JSONL dataset.

The runner writes only IDs, hashes, aggregate metrics, model identity and
latency. Query and segment bodies are deliberately excluded from its report.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.evo_reranker import (
    EvoGroup,
    EvoRerankConfig,
    EvoRerankerClient,
    EvoSegment,
    effective_evo_weight,
    fuse_evo_scores,
    select_fused_candidate_ids,
)
from evaluation.retrieval_metrics import mrr, precision_at_k, recall_at_k


VARIANTS = ("control", "evo_semantic", "policy_only", "full")
IMPLEMENTATION_FILES = (
    "core/evo_reranker.py",
    "scripts/run_evo_rerank_eval.py",
    "scripts/build_evo_eval_v2_dataset.py",
    "scripts/build_evo_eval_v3_dataset.py",
)


def _mean(values: Iterable[float]) -> float:
    rows = list(values)
    return statistics.fmean(rows) if rows else 0.0


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return float(ordered[index])


def _jaccard(left: Sequence[str], right: Sequence[str], k: int = 5) -> float:
    left_set, right_set = set(left[:k]), set(right[:k])
    union = left_set | right_set
    return len(left_set & right_set) / len(union) if union else 1.0


def _load_cases(path: Path) -> Tuple[List[Dict[str, Any]], str]:
    payload = path.read_bytes()
    cases = [json.loads(line) for line in payload.decode("utf-8").splitlines() if line.strip()]
    if not cases:
        raise ValueError("evaluation dataset is empty")
    case_ids = [str(case.get("case_id") or "") for case in cases]
    if not all(case_ids) or len(case_ids) != len(set(case_ids)):
        raise ValueError("evaluation case ids must be non-empty and unique")
    return cases, hashlib.sha256(payload).hexdigest()


def _implementation_sha256() -> str:
    digest = hashlib.sha256()
    for relative in IMPLEMENTATION_FILES:
        path = _ROOT / relative
        digest.update(relative.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _groups(case: Dict[str, Any], *, shuffled: bool = False) -> Tuple[List[EvoGroup], Dict[str, float]]:
    groups: List[EvoGroup] = []
    base_scores: Dict[str, float] = {}
    for group_index, raw_group in enumerate(case.get("groups") or []):
        raw_segments = list(raw_group.get("segments") or [])
        if shuffled:
            random.Random(f"{case['case_id']}:{group_index}").shuffle(raw_segments)
        segments: List[EvoSegment] = []
        for order, row in enumerate(raw_segments):
            segment_id = str(row["segment_id"])
            base_scores[segment_id] = float(row.get("base_score") or 0.0)
            segments.append(EvoSegment(
                segment_id=segment_id,
                order=order if shuffled else int(row["order"]),
                text=str(row["text"]),
                policy_metadata=dict(row.get("metadata") or {}),
            ))
        groups.append(EvoGroup(
            stream_id=str(raw_group["stream_id"]),
            segments=tuple(segments),
            candidate_ids=tuple(str(value) for value in raw_group.get("candidate_ids") or []),
        ))
    return groups, base_scores


def _rank_variant(
    variant: str,
    query: str,
    groups: Sequence[EvoGroup],
    base_scores: Dict[str, float],
    evo_scores: Dict[str, float],
    weight: float,
    temporal_weight: float,
    *,
    return_budget: int | None,
    admission_policy: str = "protected_top_k",
) -> Tuple[List[str], Dict[str, Any]]:
    original = {segment_id: index for index, segment_id in enumerate(base_scores)}
    final_scores: Dict[str, float] = {}
    fusion_trace: Dict[str, Any] = {"fused_scores": [], "temporal_applied": False}
    if variant == "control":
        pass
    elif variant == "evo_semantic":
        final_scores, fusion_trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores=base_scores,
            evo_scores=evo_scores,
            evo_weight=weight,
            temporal_weight=temporal_weight,
            temporal_policy_enabled=False,
        )
    elif variant == "policy_only":
        final_scores, fusion_trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores=base_scores,
            evo_scores=base_scores,
            evo_weight=0.0,
            temporal_weight=temporal_weight,
            authority_signal="base",
        )
    elif variant == "full":
        final_scores, fusion_trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores=base_scores,
            evo_scores=evo_scores,
            evo_weight=weight,
            temporal_weight=temporal_weight,
        )
    else:
        raise ValueError(f"unknown Evo evaluation variant: {variant}")
    ranked = sorted(
        base_scores,
        key=lambda segment_id: (
            final_scores.get(segment_id, base_scores[segment_id]),
            -original[segment_id],
        ),
        reverse=True,
    )
    control_order = sorted(
        base_scores,
        key=lambda segment_id: (base_scores[segment_id], -original[segment_id]),
        reverse=True,
    )
    if variant != "control":
        ranked = select_fused_candidate_ids(
            ranked,
            fusion_trace,
            return_budget=return_budget,
            control_ids=control_order,
            admission_policy=admission_policy,
        )
    elif return_budget is not None:
        ranked = ranked[: max(0, return_budget)]
    return ranked, fusion_trace


def _graded_ndcg(case: Dict[str, Any], ranking: Sequence[str], k: int = 5) -> float:
    grades = {
        str(segment["segment_id"]): int(segment.get("relevance_grade") or 0)
        for group in case.get("groups") or []
        for segment in group.get("segments") or []
    }
    if not any(grades.values()):
        for item_id in case.get("expected_ids") or []:
            grades[str(item_id)] = 1
    if not any(grades.values()):
        return 0.0

    def dcg(values: Sequence[int]) -> float:
        return sum(((2 ** value) - 1) / math.log2(index + 2) for index, value in enumerate(values))

    actual = [grades.get(item_id, 0) for item_id in ranking[:k]]
    ideal = sorted(grades.values(), reverse=True)[:k]
    denominator = dcg(ideal)
    return dcg(actual) / denominator if denominator else 0.0


def _case_metrics(case: Dict[str, Any], ranking: Sequence[str]) -> Dict[str, float]:
    answers = [str(value) for value in case.get("answer_ids") or case.get("expected_ids") or []]
    relevant = [str(value) for value in case.get("relevant_ids") or case.get("expected_ids") or []]
    stale = {str(value) for value in case.get("stale_ids") or []}
    stale_returned = sum(1 for value in ranking[:3] if value in stale)
    return {
        "recall_at_5": recall_at_k(relevant, list(ranking), 5),
        "hit_at_1": float(bool(ranking) and ranking[0] in set(answers)),
        "hit_at_3": float(bool(set(answers) & set(ranking[:3]))),
        "precision_at_3": precision_at_k(relevant, list(ranking), 3),
        "precision_at_5": precision_at_k(relevant, list(ranking), 5),
        "precision_at_returned": (
            sum(1 for value in ranking if value in set(relevant)) / len(ranking)
            if ranking else 0.0
        ),
        "mrr": mrr(answers, list(ranking)),
        "ndcg_at_5": _graded_ndcg(case, ranking, 5),
        "latest_state_accuracy": float(
            bool(ranking)
            and bool(case.get("expected_latest_id"))
            and ranking[0] == str(case["expected_latest_id"])
        ),
        "stale_memory_suppression": (
            1.0 - (stale_returned / len(stale)) if stale else 1.0
        ),
        "historical_accuracy": float(
            case.get("temporal_target") in {"historical", "as_of"}
            and bool(ranking)
            and ranking[0] in set(answers)
        ),
    }


def _case_quality(row: Dict[str, Any], side: str) -> float:
    names = ["recall_at_5", "precision_at_returned", "mrr", "ndcg_at_5"]
    if row.get("has_latest"):
        names.append("latest_state_accuracy")
    if row.get("has_stale"):
        names.append("stale_memory_suppression")
    if row.get("has_historical"):
        names.append("historical_accuracy")
    return _mean(row[side][name] for name in names)


def _case_macro_delta(row: Dict[str, Any], treatment: str = "full", control: str = "control") -> float:
    return _case_quality(row, treatment) - _case_quality(row, control)


def _bootstrap_ci(
    rows: Sequence[Dict[str, Any]],
    *,
    treatment: str = "full",
    control: str = "control",
    samples: int = 5000,
) -> Tuple[float, float]:
    deltas = [_case_macro_delta(row, treatment, control) for row in rows]
    randomizer = random.Random(20260715)
    estimates = sorted(
        _mean(deltas[randomizer.randrange(len(deltas))] for _ in deltas)
        for _ in range(samples)
    )
    return estimates[int(samples * 0.025)], estimates[min(samples - 1, int(samples * 0.975))]


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    cases, dataset_sha256 = _load_cases(Path(args.dataset))
    configs = {
        surface: EvoRerankConfig(
            surface=surface,
            mode="enforce",
            base_url=args.url.rstrip("/"),
            token=args.token,
            timeout_seconds=args.timeout,
            weight=args.document_weight if surface == "document" else args.memory_weight,
            semantic_weight=(
                args.document_semantic_weight if surface == "document" else args.memory_semantic_weight
            ),
            temporal_evo_weight=(
                args.document_temporal_evo_weight
                if surface == "document" else args.memory_temporal_evo_weight
            ),
            temporal_weight=(
                args.document_temporal_weight
                if surface == "document" else args.memory_temporal_weight
            ),
        )
        for surface in {str(case["surface"]) for case in cases}
    }
    clients = {surface: EvoRerankerClient(config) for surface, config in configs.items()}
    case_reports: List[Dict[str, Any]] = []
    all_latencies: List[float] = []
    failures = 0
    model_identity: Dict[str, str] = {}

    for case in cases:
        surface = str(case["surface"])
        config = configs[surface]
        groups, base_scores = _groups(case)
        query = str(case["query"])
        return_budget = int(case["return_budget"]) if case.get("return_budget") is not None else None
        control_ranking, _ = _rank_variant(
            "control", query, groups, base_scores, {}, 0.0, 0.0,
            return_budget=return_budget,
        )
        repeat_rankings: List[List[str]] = []
        first_rankings: Dict[str, List[str]] = {"control": control_ranking}
        first_outcome = None
        case_failed = False
        for _ in range(args.repeats):
            outcome = await clients[surface].rerank(query, groups)
            if first_outcome is None:
                first_outcome = outcome
            all_latencies.append(float(outcome.trace.get("client_duration_ms") or 0.0))
            if outcome.failed:
                failures += 1
                case_failed = True
            if outcome.failed:
                full_ranking = control_ranking
            else:
                current_rankings: Dict[str, List[str]] = {"control": control_ranking}
                for variant in VARIANTS[1:]:
                    ranking, _ = _rank_variant(
                        variant,
                        query,
                        groups,
                        base_scores,
                        outcome.scores,
                        effective_evo_weight(config, query),
                        config.temporal_weight,
                        return_budget=return_budget,
                    )
                    current_rankings[variant] = ranking
                full_ranking = current_rankings["full"]
                if len(first_rankings) == 1:
                    first_rankings = current_rankings
            repeat_rankings.append(full_ranking)
        assert first_outcome is not None
        if case_failed and len(first_rankings) == 1:
            first_rankings.update({variant: control_ranking for variant in VARIANTS[1:]})
        for key in (
            "model_id", "model_revision", "model_sha256", "tokenizer_id",
            "tokenizer_revision", "upstream_revision",
        ):
            value = str(first_outcome.trace.get(key) or "")
            if value:
                model_identity[key] = value
        if args.expected_model_revision and model_identity.get("model_revision") != args.expected_model_revision:
            raise RuntimeError("service model revision does not match --expected-model-revision")

        shuffled_groups, shuffled_base = _groups(case, shuffled=True)
        shuffled_outcome = await clients[surface].rerank(query, shuffled_groups)
        all_latencies.append(float(shuffled_outcome.trace.get("client_duration_ms") or 0.0))
        if shuffled_outcome.failed:
            failures += 1
            case_failed = True
        if shuffled_outcome.failed:
            shuffled_ranking = control_ranking
        else:
            shuffled_ranking, _ = _rank_variant(
                "full",
                query,
                shuffled_groups,
                shuffled_base,
                shuffled_outcome.scores,
                effective_evo_weight(config, query),
                config.temporal_weight,
                return_budget=return_budget,
            )
        expected = set(str(value) for value in case.get("answer_ids") or case.get("expected_ids") or [])
        correct_top1 = float(bool(repeat_rankings[0]) and repeat_rankings[0][0] in expected)
        shuffled_top1 = float(bool(shuffled_ranking) and shuffled_ranking[0] in expected)
        stability = _mean(
            _jaccard(repeat_rankings[0], ranking)
            for ranking in repeat_rankings[1:]
        ) if len(repeat_rankings) > 1 else 1.0
        report_row: Dict[str, Any] = {
            "case_id": case["case_id"],
            "category": case["category"],
            "surface": surface,
            **{
                variant: _case_metrics(case, first_rankings[variant])
                for variant in VARIANTS
            },
            "order_gain": correct_top1 - shuffled_top1,
            "top5_jaccard": stability,
            "has_latest": bool(case.get("expected_latest_id")),
            "has_stale": bool(case.get("stale_ids")),
            "has_historical": case.get("temporal_target") in {"historical", "as_of"},
            "order_sensitive": bool(case.get("order_sensitive")),
            "returned_count": len(first_rankings["full"]),
            "fallback": case_failed,
            "request_hash": str(first_outcome.trace.get("request_hash") or ""),
        }
        report_row["candidate"] = dict(report_row["full"])
        case_reports.append(report_row)

    metric_names = tuple(case_reports[0]["full"])
    def eligible(row: Dict[str, Any], name: str) -> bool:
        if name == "latest_state_accuracy":
            return bool(row["has_latest"])
        if name == "stale_memory_suppression":
            return bool(row["has_stale"])
        if name == "historical_accuracy":
            return bool(row["has_historical"])
        return True

    aggregates = {
        variant: {
            name: round(_mean(row[variant][name] for row in case_reports if eligible(row, name)), 6)
            for name in metric_names
        }
        for variant in VARIANTS
    }
    by_surface: Dict[str, Dict[str, Dict[str, float]]] = {}
    for surface in sorted({str(row["surface"]) for row in case_reports}):
        surface_rows = [row for row in case_reports if row["surface"] == surface]
        by_surface[surface] = {
            side: {
                name: round(
                    _mean(row[side][name] for row in surface_rows if eligible(row, name)), 6
                )
                for name in metric_names
            }
            for side in VARIANTS
        }
    by_category: Dict[str, Dict[str, Dict[str, float]]] = {}
    for category in sorted({str(row["category"]) for row in case_reports}):
        category_rows = [row for row in case_reports if row["category"] == category]
        by_category[category] = {
            variant: {
                name: round(
                    _mean(row[variant][name] for row in category_rows if eligible(row, name)), 6
                )
                for name in metric_names
            }
            for variant in VARIANTS
        }
    macro_by_variant = {
        variant: _mean(_case_quality(row, variant) for row in case_reports)
        for variant in VARIANTS
    }
    comparisons: Dict[str, Dict[str, Any]] = {}
    for name, treatment, control_name in (
        ("full_vs_control", "full", "control"),
        ("full_vs_policy_only", "full", "policy_only"),
    ):
        deltas = [_case_macro_delta(row, treatment, control_name) for row in case_reports]
        ci_low, ci_high = _bootstrap_ci(case_reports, treatment=treatment, control=control_name)
        comparisons[name] = {
            "delta": round(_mean(deltas), 6),
            "bootstrap_95_ci": [round(ci_low, 6), round(ci_high, 6)],
        }
    control = aggregates["control"]
    candidate = aggregates["full"]
    memory_control = by_surface.get("agent_memory", {}).get("control", {})
    memory_candidate = by_surface.get("agent_memory", {}).get("full", {})
    try:
        code_version = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=_ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        code_version = ""
    order_sensitive_rows = [row for row in case_reports if row["order_sensitive"]]
    order_gain_rows = order_sensitive_rows or case_reports
    return {
        "schema_version": (
            "docflow-evo-eval-report-v3"
            if str(cases[0].get("schema_version") or "").endswith("-v3")
            else "docflow-evo-eval-report-v2"
        ),
        "status": "complete" if not failures else "complete_with_fallbacks",
        "dataset_path": Path(args.dataset).as_posix(),
        "dataset_sha256": dataset_sha256,
        "case_count": len(cases),
        "request_count": len(cases) * (args.repeats + 1),
        "dataset_split": str(cases[0].get("split") or "unknown"),
        "development_only": all(case.get("split") in {"development", "calibration"} for case in cases),
        "release_score_eligible": False,
        "formal_validation_run": bool(
            cases[0].get("split") == "validation" and not args.validation_dry_run
        ),
        "code_version": code_version,
        "implementation_sha256": _implementation_sha256(),
        "model": model_identity,
        "parameters": {
            "document_weight": args.document_weight,
            "memory_weight": args.memory_weight,
            "document_temporal_weight": args.document_temporal_weight,
            "memory_temporal_weight": args.memory_temporal_weight,
            "document_semantic_weight": args.document_semantic_weight,
            "memory_semantic_weight": args.memory_semantic_weight,
            "document_temporal_evo_weight": args.document_temporal_evo_weight,
            "memory_temporal_evo_weight": args.memory_temporal_evo_weight,
            "admission_policy": "protected_top_k",
            "repeats": args.repeats,
        },
        "control": control,
        "candidate": candidate,
        "ablations": aggregates,
        "by_surface": by_surface,
        "by_category": by_category,
        "macro_average": {
            **{variant: round(value, 6) for variant, value in macro_by_variant.items()},
            "candidate": round(macro_by_variant["full"], 6),
            "delta": comparisons["full_vs_control"]["delta"],
            "bootstrap_95_ci": comparisons["full_vs_control"]["bootstrap_95_ci"],
        },
        "paired_comparisons": comparisons,
        "order_gain": round(_mean(row["order_gain"] for row in order_gain_rows), 6),
        "order_sensitive_case_count": len(order_sensitive_rows),
        "release_metric_projection": {
            "memory_precision_at_3": memory_candidate.get("precision_at_3"),
            "memory_hit_at_3": memory_candidate.get("hit_at_3"),
            "memory_precision_at_3_note": (
                "Dev120 has one relevant id and caps standard Precision@3 at 1/3; "
                "Evo Eval V2 uses graded labels and the actual returned-item budget."
            ),
            "latest_state_accuracy": candidate.get("latest_state_accuracy"),
            "stale_memory_suppression": memory_candidate.get("stale_memory_suppression"),
            "stale_memory_error_reduction": round(
                memory_candidate.get("stale_memory_suppression", 0.0)
                - memory_control.get("stale_memory_suppression", 0.0), 6
            ),
            "order_gain": round(_mean(row["order_gain"] for row in order_gain_rows), 6),
        },
        "top5_jaccard": round(_mean(row["top5_jaccard"] for row in case_reports), 6),
        "client_latency_ms": {
            "mean": round(_mean(all_latencies), 3),
            "p95": round(_percentile(all_latencies, 0.95), 3),
        },
        "fallback_count": failures,
        "scope_partition_leakage": None,
        "scope_partition_leakage_note": "Not measured by this model-only runner; use DocFlow scope integration tests and the Release service path.",
        "cases": case_reports,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default="evaluation/evo_dev_120.jsonl")
    parser.add_argument("--url", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--expected-model-revision", default="")
    parser.add_argument("--document-weight", type=float, default=0.50, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--memory-weight", type=float, default=0.50, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--document-semantic-weight", type=float, default=0.65, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--memory-semantic-weight", type=float, default=0.65, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--document-temporal-evo-weight", type=float, default=0.50, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--memory-temporal-evo-weight", type=float, default=0.50, choices=(0.5, 0.65, 0.8))
    parser.add_argument("--document-temporal-weight", type=float, default=0.65)
    parser.add_argument("--memory-temporal-weight", type=float, default=0.65)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--validation-run-ledger", default="")
    parser.add_argument("--validation-run-id", default="")
    parser.add_argument("--validation-dry-run", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    for name in ("document_temporal_weight", "memory_temporal_weight"):
        if not 0.0 <= getattr(args, name) <= 1.0:
            parser.error(f"--{name.replace('_', '-')} must be between 0 and 1")
    return args


def main() -> int:
    args = parse_args()
    cases, dataset_sha256 = _load_cases(Path(args.dataset))
    is_validation = str(cases[0].get("split") or "") == "validation"
    ledger_path = Path(args.validation_run_ledger) if args.validation_run_ledger else None
    if is_validation and not args.validation_dry_run:
        if not ledger_path or not args.validation_run_id:
            raise RuntimeError("formal validation requires --validation-run-ledger and --validation-run-id")
        if ledger_path.exists():
            existing = json.loads(ledger_path.read_text(encoding="utf-8"))
            if existing.get("status") == "complete":
                raise RuntimeError("the frozen validation candidate run has already been consumed")
    report = asyncio.run(run(args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if is_validation and not args.validation_dry_run and ledger_path is not None:
        payload = output.read_bytes()
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(json.dumps({
            "schema_version": "docflow-evo-validation-ledger-v1",
            "status": "complete",
            "run_id": args.validation_run_id,
            "dataset_sha256": dataset_sha256,
            "report_path": output.as_posix(),
            "report_sha256": hashlib.sha256(payload).hexdigest(),
            "code_version": report.get("code_version", ""),
            "implementation_sha256": report.get("implementation_sha256", ""),
            "model_revision": (report.get("model") or {}).get("model_revision", ""),
        }, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in (
        "status", "case_count", "request_count", "development_only", "model", "macro_average",
        "order_gain", "top5_jaccard", "client_latency_ms", "fallback_count",
    )}, ensure_ascii=False, sort_keys=True))
    return 0 if report["fallback_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
