from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence


METRICS = (
    "recall_at_requested_k",
    "context_recall_at_requested_k",
    "context_precision_at_returned",
    "answer_accuracy",
    "semantic_answer_accuracy",
    "semantic_faithfulness",
    "ragas_faithfulness",
    "ragas_context_precision",
    "ragas_context_recall",
    "ragas_factual_correctness",
)


@dataclass(frozen=True)
class TopKRun:
    top_k: int
    report_dir: Path
    summary: Dict[str, Any]
    cases: Sequence[Dict[str, Any]]


def load_topk_run(top_k: int, report_dir: str | Path) -> TopKRun:
    path = Path(report_dir)
    summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
    cases = [
        json.loads(line)
        for line in (path / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    recorded = int(summary.get("metadata", {}).get("retrieval_top_k") or top_k)
    if recorded != int(top_k):
        raise ValueError(f"report {path} records top_k={recorded}, expected {top_k}")
    return TopKRun(int(top_k), path, summary, cases)


def build_topk_ablation(runs: Sequence[TopKRun]) -> Dict[str, Any]:
    if len(runs) < 2:
        raise ValueError("Top-K ablation requires at least two runs")
    ordered = sorted(runs, key=lambda run: run.top_k)
    hashes = {str(run.summary.get("metadata", {}).get("case_hash") or "") for run in ordered}
    if len(hashes) != 1 or not next(iter(hashes), ""):
        raise ValueError("Top-K reports must use the same non-empty case hash")
    models = {str(run.summary.get("metadata", {}).get("answer_model") or "") for run in ordered}
    prompts = {str(run.summary.get("metadata", {}).get("answer_prompt_version") or "") for run in ordered}
    if len(models) != 1 or len(prompts) != 1:
        raise ValueError("Top-K reports must use the same answer model and prompt")

    rows = [_run_row(run) for run in ordered]
    coverage = ordered[0].summary.get("metadata", {}).get("evidence_complexity_audit") or {}
    qualifying = [row for row in rows if _passes_quality_floor(row)]
    recommended = _best_observed(qualifying or rows)
    coverage_warnings = list(coverage.get("warnings") or [])
    status = "validated" if qualifying and not coverage_warnings else "provisional"
    if qualifying and not coverage_warnings:
        reason = "best quality-qualified K on the observed benchmark"
    elif not qualifying:
        reason = "best observed K only; no K met every quality and latency floor"
    else:
        reason = "best observed K only; evidence-complexity coverage is incomplete"
    return {
        "schema_version": "docflow-topk-ablation-v1",
        "case_hash": next(iter(hashes)),
        "answer_model": next(iter(models)),
        "answer_prompt_version": next(iter(prompts)),
        "axis": "final_context_top_k",
        "candidate_pool_semantics": "candidate_k is measured before reranking; final Top-K is supplied to the answer model",
        "runs": rows,
        "evidence_complexity_audit": coverage,
        "recommendation": {
            "status": status,
            "top_k": recommended.get("top_k"),
            "candidate_k": recommended.get("candidate_k"),
            "reason": reason,
            "must_not_claim_global_optimum": bool(coverage_warnings or not qualifying),
        },
    }


def write_topk_ablation(payload: Mapping[str, Any], output_dir: str | Path) -> Path:
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "topk_ablation.json").write_text(
        json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (destination / "topk_ablation.md").write_text(_markdown(payload), encoding="utf-8")
    return destination


def _run_row(run: TopKRun) -> Dict[str, Any]:
    metadata = run.summary.get("metadata") or {}
    overall = run.summary.get("overall") or {}
    retrieval_counts = [len(row.get("observation", {}).get("retrieved") or []) for row in run.cases]
    candidate_pool_counts = [
        int((row.get("observation", {}).get("retrieval_trace") or {}).get("candidate_pool_count") or 0)
        for row in run.cases
        if (row.get("observation", {}).get("retrieval_trace") or {}).get("candidate_pool_count")
        not in (None, "")
    ]
    row: Dict[str, Any] = {
        "top_k": run.top_k,
        "candidate_k": int(metadata.get("retrieval_candidate_k") or 0),
        "mean_candidate_pool_count": (
            statistics.fmean(candidate_pool_counts) if candidate_pool_counts else None
        ),
        "max_candidate_pool_count": max(candidate_pool_counts) if candidate_pool_counts else None,
        "mean_returned_contexts": statistics.fmean(retrieval_counts) if retrieval_counts else 0.0,
        "p95_ms": _metric_value(metadata.get("query_latency_p95_ms") or {}),
        "failure_count": int(run.summary.get("failure_count") or 0),
        "timeout_count": int(run.summary.get("timeout_count") or 0),
        "judge_failure_count": int(metadata.get("judge_failure_count") or 0),
        "ragas_failure_count": int(metadata.get("ragas_failure_count") or 0),
        "report_dir": str(run.report_dir),
        "by_evidence_complexity": run.summary.get("by_evidence_complexity") or {},
    }
    for name in METRICS:
        row[name] = _metric_value(overall.get(name) or {})
    return row


def _metric_value(metric: Mapping[str, Any]) -> float | None:
    value = metric.get("value")
    return None if value is None else float(value)


def _passes_quality_floor(row: Mapping[str, Any]) -> bool:
    floors = {
        "context_recall_at_requested_k": 0.93,
        "semantic_answer_accuracy": 0.98,
        "semantic_faithfulness": 0.95,
        "ragas_faithfulness": 0.75,
    }
    return (
        all(int(row.get(name) or 0) == 0 for name in (
            "failure_count", "timeout_count", "judge_failure_count", "ragas_failure_count"
        ))
        and all(row.get(name) is not None and float(row[name]) >= floor for name, floor in floors.items())
        and row.get("p95_ms") is not None
        and float(row["p95_ms"]) < 30000.0
    )


def _best_observed(rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    if not rows:
        return {}
    # Once the quality floors are satisfied, prefer the smallest context.  This
    # avoids declaring a noisier/slower K superior for an immaterial score tie.
    return min(
        rows,
        key=lambda row: (
            -float(row.get("context_recall_at_requested_k") or 0.0),
            -float(row.get("ragas_factual_correctness") or 0.0),
            int(row.get("top_k") or 0),
            float(row.get("p95_ms") or float("inf")),
        ),
    )


def _fmt(value: Any) -> str:
    return "N/A" if value is None else f"{float(value):.4f}"


def _markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Top-K ablation",
        "",
        "The experiment axis is the final context Top-K supplied to the answer model. "
        "`candidate_k` is the pre-rerank candidate pool and is reported separately.",
        "",
        "| Final K | Candidate cutoff | Mean candidate pool | File Recall@K | Context Recall | Context Precision | Semantic Acc. | Faithfulness | Ragas Faith. | Ragas Factual | P95 ms | Avg returned |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in payload.get("runs") or []:
        lines.append(
            "| {top_k} | {candidate_k} | {candidate_pool} | {recall} | {context_recall} | {context_precision} | "
            "{semantic_accuracy} | {semantic_faithfulness} | {ragas_faithfulness} | "
            "{ragas_factual} | {p95} | {returned:.2f} |".format(
                top_k=row.get("top_k"),
                candidate_k=row.get("candidate_k"),
                candidate_pool=_fmt(row.get("mean_candidate_pool_count")),
                recall=_fmt(row.get("recall_at_requested_k")),
                context_recall=_fmt(row.get("context_recall_at_requested_k")),
                context_precision=_fmt(row.get("context_precision_at_returned")),
                semantic_accuracy=_fmt(row.get("semantic_answer_accuracy")),
                semantic_faithfulness=_fmt(row.get("semantic_faithfulness")),
                ragas_faithfulness=_fmt(row.get("ragas_faithfulness")),
                ragas_factual=_fmt(row.get("ragas_factual_correctness")),
                p95=_fmt(row.get("p95_ms")),
                returned=float(row.get("mean_returned_contexts") or 0.0),
            )
        )
    recommendation = payload.get("recommendation") or {}
    audit = payload.get("evidence_complexity_audit") or {}
    lines.extend([
        "",
        "## Recommendation",
        "",
        f"- Status: `{recommendation.get('status', 'unknown')}`",
        f"- Best observed operating point: final K `{recommendation.get('top_k')}`, candidate K `{recommendation.get('candidate_k')}`.",
        f"- Basis: {recommendation.get('reason', '')}.",
        "",
        "## Coverage audit",
        "",
        f"- Evidence-shape counts: `{json.dumps(audit.get('counts') or {}, ensure_ascii=False, sort_keys=True)}`",
        f"- Maximum gold evidence references in one case: `{audit.get('max_gold_evidence_refs', 0)}`",
        f"- Warnings: `{', '.join(audit.get('warnings') or []) or 'none'}`",
        "",
    ])
    if recommendation.get("must_not_claim_global_optimum"):
        if audit.get("warnings"):
            lines.append(
                "This result is provisional: it identifies the best observed K on this dataset, "
                "not a globally optimal production setting. Resolve the coverage-audit warnings before making that claim."
            )
        else:
            lines.append(
                "No tested K met every quality and latency floor, so no production default can be recommended yet."
            )
        lines.append("")
    return "\n".join(lines)
