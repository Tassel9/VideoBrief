#!/usr/bin/env python3
"""Compare two RAG quant JSON reports and write a Markdown summary."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional


METRIC_COLUMNS = [
    "variant",
    "case_count",
    "recall_at_5",
    "legacy_precision_at_5",
    "precision_at_returned",
    "hit_at_1",
    "mrr_at_5",
    "context_recall_at_5",
    "context_precision_at_returned",
    "evidence_noise_rate",
    "top1_context_accuracy",
    "answer_correctness",
    "citation_accuracy",
    "refusal_accuracy",
    "faithfulness",
    "avg_latency_ms",
    "cache_hit_rate",
]


def _load(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _metrics(report: Dict[str, Any]) -> Dict[str, Any]:
    return dict(report.get("metrics") or {})


def _variant_label(report: Dict[str, Any]) -> str:
    metrics = _metrics(report)
    base = str(metrics.get("variant") or report.get("variant") or "unknown")
    reproducibility = report.get("reproducibility") or {}
    if "cross_encoder_config" not in reproducibility:
        return base
    reranker = reproducibility.get("cross_encoder_config") or {}
    mode = str(reranker.get("mode") or "disabled")
    if mode == "disabled":
        return f"{base} (reranker=disabled)"
    model = str(reranker.get("model_name") or "cross-encoder").rsplit("/", 1)[-1]
    return f"{base} + {model} ({mode})"


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _delta(after: Any, before: Any) -> str:
    if not isinstance(after, (int, float)) or not isinstance(before, (int, float)):
        return ""
    diff = after - before
    sign = "+" if diff >= 0 else ""
    return f"{sign}{diff:.4f}"


def _top_cases(report: Dict[str, Any], field: str, limit: int = 5) -> List[Dict[str, Any]]:
    rows = list(report.get("per_case") or [])
    return sorted(rows, key=lambda r: int(r.get(field, 0)), reverse=True)[:limit]


def _category_rows(report: Dict[str, Any], group: str, limit: Optional[int] = None) -> List[tuple[str, Dict[str, Any]]]:
    rows = list((report.get("category_metrics") or {}).get(group, {}).items())
    rows.sort(key=lambda item: int(item[1].get("case_count", 0)), reverse=True)
    return rows[:limit] if limit is not None else rows


def _target_status(value: Any, target: float) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return "pass" if float(value) >= target else "fail"


def _case_level_diff(
    baseline: Dict[str, Any], after: Dict[str, Any]
) -> Dict[str, Any]:
    control = {str(row.get("id")): row for row in baseline.get("per_case") or []}
    treatment = {str(row.get("id")): row for row in after.get("per_case") or []}
    comparable_ids = sorted(set(control) & set(treatment))
    rows = []
    exact_matches = 0
    for case_id in comparable_ids:
        before = control[case_id]
        current = treatment[case_id]
        before_ids = list(before.get("retrieved_chunk_ids") or [])
        current_ids = list(current.get("retrieved_chunk_ids") or [])
        exact = before_ids == current_ids
        exact_matches += int(exact)
        if not exact:
            rows.append({
                "id": case_id,
                "query": current.get("query") or before.get("query") or "",
                "route": current.get("route_mode") or "",
                "control": before_ids,
                "treatment": current_ids,
                "hit_at_1_delta": _delta(current.get("hit_at_1"), before.get("hit_at_1")),
                "recall_at_5_delta": _delta(
                    current.get("recall_at_5"), before.get("recall_at_5")
                ),
            })
    return {
        "comparable_count": len(comparable_ids),
        "exact_match_count": exact_matches,
        "exact_match_rate": exact_matches / len(comparable_ids) if comparable_ids else 0.0,
        "changed": rows,
    }


def build_markdown(
    baseline: Dict[str, Any],
    after: Dict[str, Any],
    extra_reports: Optional[List[Dict[str, Any]]] = None,
) -> str:
    base_m = _metrics(baseline)
    after_m = _metrics(after)
    all_reports = [baseline] + list(extra_reports or []) + [after]

    lines: List[str] = []
    lines.append("# DocFlow RAG Quant Comparison")
    lines.append("")
    lines.append(f"- baseline: `{_variant_label(baseline)}`")
    lines.append(f"- after: `{_variant_label(after)}`")
    lines.append(f"- cases: `{after_m.get('case_count', 0)}`")
    lines.append("")
    lines.append("## Execution Provenance")
    lines.append("")
    lines.append("| role | path | execution_class | policy_version | index_version | code_revision | metric_kind |")
    lines.append("|---|---|---|---|---|---|---|")
    for role, report in (("control", baseline), ("treatment", after)):
        reproducibility = report.get("reproducibility") or {}
        code_revision = str(reproducibility.get("code_revision") or "")
        if not code_revision or code_revision == "unknown":
            code_revision = str(reproducibility.get("code_fingerprint") or "unknown")[:12]
        lines.append(
            f"| {role} | {report.get('evaluation_path', 'legacy')} | "
            f"{report.get('execution_class', 'legacy')} | "
            f"{reproducibility.get('policy_version', 'unknown')} | "
            f"{reproducibility.get('index_version', 'unknown')} | "
            f"{code_revision} | "
            f"{report.get('metric_kind', 'legacy')} |"
        )
    lines.append("")
    baseline_index = (baseline.get("reproducibility") or {}).get("index_version")
    after_index = (after.get("reproducibility") or {}).get("index_version")
    if baseline_index and after_index:
        lines.append(f"- index drift: `{'none' if baseline_index == after_index else 'detected'}`")
        lines.append("")
    lines.append("| variant | cases | recall@5 | legacy P@5 | P@returned | hit@1 | mrr@5 | context recall | context P@returned | noise | top1 | answer | citation | refusal | faithfulness | latency | cache |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for report in all_reports:
        m = _metrics(report)
        m["variant"] = _variant_label(report)
        lines.append(
            "| "
            + " | ".join(_fmt(m.get(col, "")) for col in METRIC_COLUMNS)
            + " |"
        )
    lines.append("")
    lines.append("| metric | delta |")
    lines.append("|---|---:|")
    for col in METRIC_COLUMNS[2:]:
        lines.append(f"| {col} | {_delta(after_m.get(col), base_m.get(col))} |")
    lines.append("")

    if str(after_m.get("variant", "")).startswith("hybrid_dynamic_router") or after_m.get("variant") == "shared_policy":
        lines.append("## R-RAG11 Target Check")
        lines.append("")
        lines.append("| metric | value | target | status |")
        lines.append("|---|---:|---:|---|")
        for metric, target in (
            ("recall_at_5", 0.97),
            ("context_recall_at_5", 0.93),
            ("hit_at_1", 0.85),
            ("mrr_at_5", 0.90),
            ("precision_at_returned", 0.60),
            ("context_precision_at_returned", 0.60),
        ):
            value = after_m.get(metric)
            lines.append(f"| {metric} | {_fmt(value)} | {target:.4f} | {_target_status(value, target)} |")
        noise = after_m.get("evidence_noise_rate")
        lines.append(f"| evidence_noise_rate | {_fmt(noise)} | <=0.4000 | {'pass' if isinstance(noise, (int, float)) and noise <= 0.40 else 'fail'} |")
        lines.append("")

    case_diff = _case_level_diff(baseline, after)
    if case_diff["comparable_count"]:
        lines.append("## Control/Treatment Case-level Diff")
        lines.append("")
        lines.append(
            f"- exact Top-K match: `{case_diff['exact_match_count']}/{case_diff['comparable_count']}` "
            f"(`{case_diff['exact_match_rate']:.4f}`)"
        )
        lines.append(f"- changed cases: `{len(case_diff['changed'])}`")
        lines.append("")
        lines.append("| case | query | route | control chunks | treatment chunks | hit@1 delta | recall@5 delta |")
        lines.append("|---|---|---|---|---|---:|---:|")
        for row in case_diff["changed"]:
            query = str(row["query"]).replace("|", "\\|")
            lines.append(
                f"| {row['id']} | {query} | {row['route']} | "
                f"{', '.join(row['control'])} | {', '.join(row['treatment'])} | "
                f"{row['hit_at_1_delta']} | {row['recall_at_5_delta']} |"
            )
        lines.append("")

    if after.get("category_metrics"):
        lines.append("## Category Breakdown")
        lines.append("")
        lines.append("### By Type")
        lines.append("")
        lines.append("| type | cases | recall@5 | precision@5 | context_recall@5 | context_precision@5 | hit@1 | mrr@5 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for name, metrics in _category_rows(after, "by_type"):
            lines.append(
                f"| {name} | {metrics.get('case_count', 0)} | "
                f"{_fmt(metrics.get('recall_at_5', 0.0))} | "
                f"{_fmt(metrics.get('precision_at_5', 0.0))} | "
                f"{_fmt(metrics.get('context_recall_at_k', 0.0))} | "
                f"{_fmt(metrics.get('context_precision_at_k', 0.0))} | "
                f"{_fmt(metrics.get('hit_at_1', 0.0))} | "
                f"{_fmt(metrics.get('mrr_at_5', 0.0))} |"
            )
        lines.append("")
        lines.append("### Top Tags")
        lines.append("")
        lines.append("| tag | cases | recall@5 | precision@5 | context_recall@5 | context_precision@5 | hit@1 | mrr@5 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for name, metrics in _category_rows(after, "by_tag", limit=12):
            safe_name = str(name).replace("|", "\\|")
            lines.append(
                f"| {safe_name} | {metrics.get('case_count', 0)} | "
                f"{_fmt(metrics.get('recall_at_5', 0.0))} | "
                f"{_fmt(metrics.get('precision_at_5', 0.0))} | "
                f"{_fmt(metrics.get('context_recall_at_k', 0.0))} | "
                f"{_fmt(metrics.get('context_precision_at_k', 0.0))} | "
                f"{_fmt(metrics.get('hit_at_1', 0.0))} | "
                f"{_fmt(metrics.get('mrr_at_5', 0.0))} |"
            )
        lines.append("")

    summary = (
        f"RAG 量化结果：Recall@5 {_fmt(base_m.get('recall_at_5', 0.0))} -> "
        f"{_fmt(after_m.get('recall_at_5', 0.0))}，"
        f"context_recall@5 {_fmt(base_m.get('context_recall_at_5', 0.0))} -> "
        f"{_fmt(after_m.get('context_recall_at_5', 0.0))}，"
        f"faithfulness {_fmt(base_m.get('faithfulness', 0.0))} -> {_fmt(after_m.get('faithfulness', 0.0))}。"
    )
    lines.append("## Summary")
    lines.append("")
    lines.append(summary)
    lines.append("")

    for title, field in (
        ("失败 case Top 5", "missing_fact_count"),
        ("噪音 chunk Top 5", "noise_chunk_count"),
        ("不忠实答案 Top 5", "unsupported_claim_count"),
    ):
        lines.append(f"## {title}")
        lines.append("")
        lines.append("| case | query | value | retrieved_doc_ids |")
        lines.append("|---|---|---:|---|")
        for row in _top_cases(after, field):
            query = str(row.get("query", "")).replace("|", "\\|")
            retrieved = ", ".join(row.get("retrieved_doc_ids") or [])
            lines.append(f"| {row.get('id', '')} | {query} | {row.get(field, 0)} | {retrieved} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare RAG quant reports")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--extra", nargs="*", default=[], help="optional extra reports to include in the metric table")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    markdown = build_markdown(
        _load(args.baseline),
        _load(args.after),
        extra_reports=[_load(path) for path in args.extra],
    )
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(markdown, encoding="utf-8")
    print(f"comparison report saved: {out}")


if __name__ == "__main__":
    main()
