from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Mapping


TERMINATION_MARKERS = (
    "检测到重复执行模式",
    "达到最大迭代",
    "repetition_detected",
    "dead loop",
    "内部终止",
)


def metric(group: Mapping[str, Any], name: str) -> float | None:
    value = (group.get(name) or {}).get("value")
    return None if value is None else float(value)


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the RAG repair-plan acceptance audit")
    parser.add_argument("report_dir")
    parser.add_argument("--control-summary", required=True)
    args = parser.parse_args()

    report_dir = Path(args.report_dir).resolve()
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    control = json.loads(Path(args.control_summary).read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (report_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    overall = summary["overall"]
    modalities = summary["by_modality"]
    internal_count = sum(
        any(marker.lower() in str(row["observation"].get("answer") or "").lower() for marker in TERMINATION_MARKERS)
        for row in rows
    )
    false_positive_count = sum(
        (row.get("scores", {}).get("answer_accuracy") or {}).get("value") == 1.0
        and (row.get("scores", {}).get("semantic_answer_accuracy") or {}).get("value", 1.0) < 0.5
        for row in rows
    )
    semantic_faithfulness_min = min(
        value
        for value in (metric(group, "semantic_faithfulness") for group in modalities.values())
        if value is not None
    )

    checks = [
        ("服务失败数", summary["failure_count"], "= 0", summary["failure_count"] == 0),
        ("Judge 失败数", summary["metadata"]["judge_failure_count"], "= 0", summary["metadata"]["judge_failure_count"] == 0),
        ("Ragas 失败数", summary["metadata"]["ragas_failure_count"], "= 0", summary["metadata"]["ragas_failure_count"] == 0),
        ("内部死循环提示", internal_count, "= 0", internal_count == 0),
        ("Refusal Accuracy", metric(overall, "refusal_accuracy"), "= 1.0", metric(overall, "refusal_accuracy") == 1.0),
        ("项目准确率误命中", false_positive_count, "= 0", false_positive_count == 0),
        ("Semantic Answer Accuracy（总体）", metric(overall, "semantic_answer_accuracy"), "≥ 0.98", metric(overall, "semantic_answer_accuracy") >= 0.98),
        ("Semantic Answer Accuracy（DOCX）", metric(modalities["docx"], "semantic_answer_accuracy"), "≥ 0.95", metric(modalities["docx"], "semantic_answer_accuracy") >= 0.95),
        ("Semantic Answer Accuracy（XLSX）", metric(modalities["xlsx"], "semantic_answer_accuracy"), "≥ 0.95", metric(modalities["xlsx"], "semantic_answer_accuracy") >= 0.95),
        ("Semantic Faithfulness（各格式最低）", semantic_faithfulness_min, "≥ 0.95", semantic_faithfulness_min >= 0.95),
        ("Ragas Faithfulness（总体）", metric(overall, "ragas_faithfulness"), "≥ 0.75", metric(overall, "ragas_faithfulness") >= 0.75),
        ("Ragas Faithfulness（DOCX）", metric(modalities["docx"], "ragas_faithfulness"), "≥ 0.65", metric(modalities["docx"], "ragas_faithfulness") >= 0.65),
        ("Ragas Faithfulness（XLSX）", metric(modalities["xlsx"], "ragas_faithfulness"), "≥ 0.65", metric(modalities["xlsx"], "ragas_faithfulness") >= 0.65),
        ("Recall@5", metric(overall, "recall_at_5"), "≥ 0.97", metric(overall, "recall_at_5") >= 0.97),
        ("Context Recall@5", metric(overall, "context_recall_at_5"), "≥ 0.93", metric(overall, "context_recall_at_5") >= 0.93),
        ("查询 P95（秒）", summary["metadata"]["query_latency_p95_ms"]["value"] / 1000.0, "< 30", summary["metadata"]["query_latency_p95_ms"]["value"] < 30000.0),
    ]
    passed = all(check[3] for check in checks)
    payload = {
        "status": "pass" if passed else "fail",
        "report": str(report_dir),
        "control": str(Path(args.control_summary).resolve()),
        "nightly_non_independent": not bool(summary["metadata"].get("judge_independent")),
        "hard_gate_passed": bool(summary.get("hard_gate_passed")),
        "checks": [
            {"name": name, "actual": actual, "threshold": threshold, "passed": ok}
            for name, actual, threshold, ok in checks
        ],
    }
    (report_dir / "plan_acceptance.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        "# RAG 修复计划最终验收",
        "",
        f"- 结论：**{'PASS' if passed else 'FAIL'}**",
        f"- 候选报告：`{report_dir}`",
        f"- 对照报告：`{Path(args.control_summary).resolve()}`",
        "- 评测类型：Nightly；生成与评审均为 DeepSeek，同供应商，非独立 Release 评审。",
        f"- 冻结集：{summary['metadata']['case_count']} 条；General Prompt `{summary['metadata']['answer_prompt_version']}`。",
        "",
        "## 验收项",
        "",
        "| 验收项 | 实测 | 标准 | 结果 |",
        "|---|---:|---:|---|",
    ]
    for name, actual, threshold, ok in checks:
        rendered = f"{actual:.4f}" if isinstance(actual, float) else str(actual)
        lines.append(f"| {name} | {rendered} | {threshold} | {'PASS' if ok else 'FAIL'} |")
    lines.extend([
        "",
        "## 评测边界",
        "",
        f"- 通用硬门禁：`{'PASS' if summary.get('hard_gate_passed') else 'FAIL'}`。",
        f"- Ragas Context Recall（诊断项）：`{metric(overall, 'ragas_context_recall'):.4f}`；不替代基于 gold locator 的 Context Recall@5。",
        "- `release_eligible=false` 是因为本轮同供应商评审，仅作为 Nightly，不是独立 Release 评审。",
    ])
    (report_dir / "plan_acceptance.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(report_dir / "plan_acceptance.md")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
