from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from evaluation.document_benchmark_metrics import GateResult, MetricValue
from evaluation.document_benchmark_judge import human_review_complete, select_human_review_cases


def write_benchmark_report(
    output_dir: str | Path,
    *,
    metadata: Dict[str, Any],
    overall: Dict[str, MetricValue],
    by_modality: Dict[str, Dict[str, MetricValue]],
    by_evidence_complexity: Optional[Dict[str, Dict[str, MetricValue]]] = None,
    gates: Iterable[GateResult],
    cases: Iterable[Dict[str, Any]],
    comparison: Optional[Dict[str, Any]] = None,
) -> Path:
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    case_rows = list(cases)
    gate_rows = [asdict(gate) for gate in gates]
    hard_gate_passed = all(row["passed"] for row in gate_rows if row["hard"])
    review_ids = set(select_human_review_cases(case_rows))
    completed_review_ids = {
        str(row.get("case", {}).get("case_id", ""))
        for row in case_rows
        if human_review_complete(
            row.get("observation", {}).get("human_review") or {},
            require_dual=metadata.get("profile") == "release",
        )
    }
    reviews_complete = review_ids.issubset(completed_review_ids)
    release_profile = metadata.get("profile") == "release"
    summary = {
        "report_schema_version": "multidoc-eval-report-v2",
        "metadata": metadata,
        "overall": {name: value.to_dict() for name, value in overall.items()},
        "by_modality": {
            modality: {name: value.to_dict() for name, value in metrics.items()}
            for modality, metrics in by_modality.items()
        },
        "by_evidence_complexity": {
            complexity: {name: value.to_dict() for name, value in metrics.items()}
            for complexity, metrics in (by_evidence_complexity or {}).items()
        },
        "gates": gate_rows,
        "metric_coverage": _metric_coverage(case_rows),
        "hard_gate_passed": hard_gate_passed,
        "human_review": {
            "required_case_count": len(review_ids),
            "completed_case_count": len(review_ids.intersection(completed_review_ids)),
            "complete": reviews_complete,
        },
        "release_eligible": bool(
            hard_gate_passed
            and metadata.get("judge_independent", not release_profile)
            and (
                not metadata.get("ragas_enabled", False)
                or metadata.get("ragas_independent", False)
            )
            and (reviews_complete or not release_profile)
        ),
        "failure_count": sum(row.get("observation", {}).get("status") != "success" for row in case_rows),
        "timeout_count": sum(str(row.get("observation", {}).get("error_code", "")).endswith("TIMEOUT") for row in case_rows),
    }
    (destination / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (destination / "summary.md").write_text(_summary_markdown(summary), encoding="utf-8")
    _write_jsonl(destination / "cases.jsonl", case_rows)
    _write_jsonl(
        destination / "failures.jsonl",
        [row for row in case_rows if row.get("observation", {}).get("status") != "success"],
    )
    _write_human_review_queue(destination, case_rows)
    comparison_payload = comparison or {"status": "not_requested"}
    (destination / "comparison.md").write_text(_comparison_markdown(comparison_payload), encoding="utf-8")
    return destination


def _write_human_review_queue(destination: Path, case_rows: List[Dict[str, Any]]) -> None:
    selected_ids = set(select_human_review_cases(case_rows))
    representatives: Dict[str, Dict[str, Any]] = {}
    for row in case_rows:
        case_id = str(row.get("case", {}).get("case_id", ""))
        if case_id in selected_ids and case_id not in representatives:
            representatives[case_id] = row
    queue = []
    for case_id in sorted(representatives):
        row = representatives[case_id]
        existing_review = row.get("observation", {}).get("human_review") or {}
        queue.append({
            "case_id": case_id,
            "case": row.get("case", {}),
            "answer": row.get("observation", {}).get("answer", ""),
            "retrieved": row.get("observation", {}).get("retrieved", []),
            "deterministic_scores": row.get("scores", {}),
            "semantic_judge": row.get("observation", {}).get("semantic_judge", {}),
            "human_review": {
                "reviews": existing_review.get("reviews") or [
                    {"reviewer": "", "accuracy": None, "faithfulness": None,
                     "citation_correct": None, "refusal_correct": None,
                     "verdict": None, "notes": ""},
                    {"reviewer": "", "accuracy": None, "faithfulness": None,
                     "citation_correct": None, "refusal_correct": None,
                     "verdict": None, "notes": ""},
                ],
                "adjudication": existing_review.get("adjudication") or {
                    "reviewer": "", "verdict": None, "notes": ""
                },
            },
        })
    _write_jsonl(destination / "human_review_queue.jsonl", queue)
    (destination / "human_review_instructions.md").write_text(
        "# Human review queue\n\n"
        f"Selected `{len(queue)}` unique cases using the fixed 10% per-format sample plus all failures, "
        "refusals, deterministic/Judge disagreements, and Judge vote disagreements.\n\n"
        "Complete two independent entries under `human_review.reviews`. If their verdicts differ, "
        "a third reviewer must complete `human_review.adjudication`. Do not overwrite deterministic "
        "or semantic-Judge results.\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )


def _metric_coverage(case_rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    names = sorted({name for row in case_rows for name in (row.get("scores") or {})})
    total = len(case_rows)
    coverage: Dict[str, Dict[str, Any]] = {}
    for name in names:
        applicable = sum(
            (row.get("scores", {}).get(name) or {}).get("value") is not None
            for row in case_rows
        )
        coverage[name] = {
            "applicable": applicable,
            "total": total,
            "rate": applicable / total if total else 0.0,
        }
    return coverage


def _summary_markdown(summary: Dict[str, Any]) -> str:
    lines = [
        "# Document benchmark summary",
        "",
        f"- Run ID: `{summary['metadata'].get('run_id', '')}`",
        f"- Case hash: `{summary['metadata'].get('case_hash', '')}`",
        f"- Hard gates: `{'PASS' if summary['hard_gate_passed'] else 'FAIL'}`",
        f"- Release eligible: `{'YES' if summary['release_eligible'] else 'NO'}`",
        f"- Human review: `{summary['human_review']['completed_case_count']}/{summary['human_review']['required_case_count']}`",
        f"- Failures: `{summary['failure_count']}`; timeouts: `{summary['timeout_count']}`",
        "",
        "## Overall metrics",
        "",
        "| Metric | Value | N |",
        "|---|---:|---:|",
    ]
    for name, metric in sorted(summary["overall"].items()):
        value = "N/A" if metric["value"] is None else f"{metric['value']:.4f}"
        lines.append(f"| {name} | {value} | {metric['denominator']} |")
    if summary.get("by_evidence_complexity"):
        lines.extend([
            "",
            "## Evidence-complexity slices",
            "",
            "| Complexity | Context Recall@requested K | Context Precision@returned | Semantic accuracy | Ragas faithfulness |",
            "|---|---:|---:|---:|---:|",
        ])
        for complexity, metrics in sorted(summary["by_evidence_complexity"].items()):
            values = []
            for name in (
                "context_recall_at_requested_k",
                "context_precision_at_returned",
                "semantic_answer_accuracy",
                "ragas_faithfulness",
            ):
                value = (metrics.get(name) or {}).get("value")
                values.append("N/A" if value is None else f"{value:.4f}")
            lines.append(f"| {complexity} | {' | '.join(values)} |")
    lines.extend(["", "## Release gates", "", "| Gate | Actual | Rule | Result |", "|---|---:|---:|---|"])
    for gate in summary["gates"]:
        actual = "N/A" if gate["actual"] is None else f"{gate['actual']:.4f}"
        lines.append(f"| {gate['name']} | {actual} | {gate['operator']} {gate['threshold']:.4f} | {gate['status'].upper()} |")
    lines.append("")
    lines.append(
        "Ragas metrics are aggregated above when enabled. Semantic Judge, raw Ragas results, "
        "and human-review fields are also retained in cases.jsonl; none replaces project-specific gates."
    )
    lines.append("")
    return "\n".join(lines)


def _comparison_markdown(comparison: Dict[str, Any]) -> str:
    if comparison.get("status") == "hash_mismatch":
        return "# Comparison\n\nComparison refused: case hashes differ. No improvement claim was generated.\n"
    if comparison.get("status") != "ok":
        reason = comparison.get("status", "not_requested")
        return f"# Comparison\n\nNo valid Control/Candidate comparison was generated (`{reason}`).\n"
    ci = comparison.get("bootstrap_ci_95") or {}
    lines = [
        "# Control / Candidate comparison",
        "",
        f"Case hash: `{comparison.get('case_hash', '')}`",
        f"Paired unique cases: `{comparison.get('paired_case_count', 0)}`",
        f"Primary macro delta: `{comparison.get('macro_delta', 0.0):+.4f}`",
        f"Paired Bootstrap 95% CI: `[{ci.get('lower', 0.0):+.4f}, {ci.get('upper', 0.0):+.4f}]`",
        "",
        "## Per-format macro delta",
        "",
    ]
    for name, value in sorted((comparison.get("per_modality_deltas") or {}).items()):
        lines.append(f"- {name}: {value:+.4f}")
    lines.extend(["", "## Aggregate metric delta", ""])
    for name, value in sorted((comparison.get("deltas") or {}).items()):
        lines.append(f"- {name}: {value:+.4f}")
    latency = comparison.get("query_p95_ms") or {}
    cost = comparison.get("mean_case_cost_usd") or {}
    lines.extend([
        "",
        f"Query P95 (Control/Candidate ms): `{latency.get('control')}` / `{latency.get('candidate')}`",
        f"Mean answer cost (Control/Candidate USD): `{cost.get('control')}` / `{cost.get('candidate')}`",
    ])
    return "\n".join(lines) + "\n"
