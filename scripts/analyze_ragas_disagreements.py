from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any, Iterable, Mapping, Sequence


DEFAULT_REPORT = (
    Path(__file__).resolve().parents[1]
    / "reports"
    / "document_benchmark"
    / "nightly-ragas-deepseek-20260807-v3"
    / "cases.jsonl"
)

TERMINATION_MARKERS = (
    "检测到重复执行模式",
    "提前终止",
    "dead loop",
    "dead-loop",
)
REFUSAL_MARKERS = (
    "无法确认",
    "无法确定",
    "无法判断",
    "无法回答",
    "不能确认",
    "不能确定",
    "不足以确认",
    "不足以判断",
    "无法可靠",
)
CROSS_FIELD_CAVEAT_MARKERS = (
    "无法关联",
    "不能关联",
    "无法建立",
    "不能建立",
    "不一定对应",
    "可能不是同一",
    "可能属于不同",
    "完整表格",
    "完整行",
    "相邻行",
    "不同的行",
    "不同记录",
    "100%",
)
POLICY_EXTRAPOLATION_MARKERS = (
    "暂停",
    "有效性",
    "是否有效",
    "适用性",
    "版本状态",
)
GENERIC_CAVEAT_MARKERS = (
    "建议",
    "可能",
    "推断",
    "需要进一步",
    "需进一步",
    "仅供参考",
)

PRIMARY_CAUSE_LABELS = {
    "agent_runtime_termination": "代理运行时提前终止",
    "generator_over_refusal": "生成端过度拒答",
    "cross_field_association_caveat": "跨字段关联过度保守",
    "irrelevant_context_extrapolation": "无关上下文引发外推",
    "unsupported_elaboration_or_metric_disagreement": "附加陈述/评测粒度分歧",
    "requires_human_review": "需要人工复核",
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit low Ragas scores and disagreements in a document benchmark report."
    )
    parser.add_argument("cases", nargs="?", default=str(DEFAULT_REPORT))
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--faithfulness-threshold", type=float, default=0.5)
    args = parser.parse_args()

    source = Path(args.cases).resolve()
    rows = load_jsonl(source)
    output_dir = Path(args.output_dir).resolve() if args.output_dir else source.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    audit = build_audit(
        rows,
        source=source,
        limit=max(args.limit, 1),
        faithfulness_threshold=args.faithfulness_threshold,
    )
    jsonl_path = output_dir / "ragas_low_cases.jsonl"
    markdown_path = output_dir / "ragas_disagreement_audit.md"
    write_jsonl(jsonl_path, audit["low_cases"])
    markdown_path.write_text(render_markdown(audit), encoding="utf-8")

    print(markdown_path)
    print(jsonl_path)
    return 0


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    payload = "\n".join(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows)
    path.write_text(payload + ("\n" if payload else ""), encoding="utf-8")


def metric_value(row: Mapping[str, Any], name: str) -> float | None:
    metric = row.get("scores", {}).get(name, {})
    if metric.get("status") != "measured" or metric.get("value") is None:
        return None
    return float(metric["value"])


def question_family(case: Mapping[str, Any]) -> str:
    question = str(case.get("question") or "")
    facts = " ".join(str(value) for value in case.get("gold_facts", []))
    if "制度编号" in question or "policy_code=" in facts:
        return "policy_code"
    if "owner=" in facts and "region=" in facts:
        return "owner_region"
    if "region=" in facts and "base_amount=" in facts:
        return "region_amount"
    if case.get("answer_type") == "number" and len(case.get("gold_facts", [])) >= 2:
        return "calculation"
    return "other"


def diagnose_case(row: Mapping[str, Any]) -> dict[str, Any]:
    case = row.get("case", {})
    observation = row.get("observation", {})
    answer = str(observation.get("answer") or "")
    family = question_family(case)
    ragas_faith = metric_value(row, "ragas_faithfulness")
    ragas_factual = metric_value(row, "ragas_factual_correctness")
    semantic_faith = metric_value(row, "semantic_faithfulness")
    semantic_accuracy = metric_value(row, "semantic_answer_accuracy")
    project_accuracy = metric_value(row, "answer_accuracy")

    flags: list[str] = []
    if _contains_any(answer, TERMINATION_MARKERS):
        primary_cause = "agent_runtime_termination"
        flags.append("primary_answer_failure")
    elif _contains_any(answer, REFUSAL_MARKERS) and _below(semantic_accuracy, 0.5):
        primary_cause = "generator_over_refusal"
        flags.append("primary_answer_failure")
    elif family in {"owner_region", "region_amount"} and _contains_any(
        answer, CROSS_FIELD_CAVEAT_MARKERS
    ):
        primary_cause = "cross_field_association_caveat"
    elif family == "policy_code" and _contains_any(answer, POLICY_EXTRAPOLATION_MARKERS):
        primary_cause = "irrelevant_context_extrapolation"
    elif _at_least(semantic_faith, 0.95) and _below(ragas_faith, 0.5):
        primary_cause = "unsupported_elaboration_or_metric_disagreement"
    else:
        primary_cause = "requires_human_review"

    if _at_least(semantic_faith, 0.95) and _below(ragas_faith, 0.5):
        flags.append("semantic_ragas_faithfulness_disagreement")
    if (
        _at_least(project_accuracy, 1.0)
        and _at_least(semantic_accuracy, 0.95)
        and _below(ragas_factual, 0.5)
    ):
        flags.append("factual_reference_mismatch_risk")
    if _at_least(project_accuracy, 1.0) and _below(semantic_accuracy, 0.5):
        flags.append("project_accuracy_false_positive")
    if _contains_any(answer, GENERIC_CAVEAT_MARKERS):
        flags.append("generic_caveat_or_recommendation")
    if _below(semantic_accuracy, 0.5) and "primary_answer_failure" not in flags:
        flags.append("primary_answer_failure")

    return {
        "primary_cause": primary_cause,
        "primary_cause_zh": PRIMARY_CAUSE_LABELS[primary_cause],
        "flags": flags,
        "question_family": family,
    }


def build_audit(
    rows: Sequence[Mapping[str, Any]],
    *,
    source: Path,
    limit: int,
    faithfulness_threshold: float,
) -> dict[str, Any]:
    applicable = [row for row in rows if metric_value(row, "ragas_faithfulness") is not None]
    ranked = sorted(
        applicable,
        key=lambda row: (
            metric_value(row, "ragas_faithfulness") or 0.0,
            metric_value(row, "ragas_factual_correctness") or 0.0,
            str(row.get("case", {}).get("case_id") or ""),
        ),
    )

    low_cases: list[dict[str, Any]] = []
    for rank, row in enumerate(ranked[:limit], start=1):
        case = row.get("case", {})
        observation = row.get("observation", {})
        diagnosis = diagnose_case(row)
        judge = observation.get("semantic_judge") or {}
        low_cases.append(
            {
                "rank": rank,
                "case_id": case.get("case_id"),
                "modality": case.get("modality"),
                "question_family": diagnosis["question_family"],
                "question": case.get("question"),
                "answer": observation.get("answer"),
                "reference_answers": case.get("gold_answers", []),
                "reference_facts": case.get("gold_facts", []),
                "retrieved_contexts": [
                    {
                        "content": item.get("content_preview"),
                        "source_id": item.get("source_id"),
                        "locator": item.get("locator"),
                    }
                    for item in observation.get("retrieved", [])
                ],
                "metrics": {
                    name: metric_value(row, name)
                    for name in (
                        "ragas_faithfulness",
                        "ragas_factual_correctness",
                        "ragas_context_precision",
                        "ragas_context_recall",
                        "semantic_faithfulness",
                        "semantic_answer_accuracy",
                        "answer_accuracy",
                    )
                },
                "semantic_judge_reason": _judge_reason(judge),
                "primary_cause": diagnosis["primary_cause"],
                "primary_cause_zh": diagnosis["primary_cause_zh"],
                "diagnostic_flags": diagnosis["flags"],
            }
        )

    modality_rows: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in applicable:
        modality_rows[str(row.get("case", {}).get("modality") or "unknown")].append(row)

    by_modality = []
    for modality in sorted(modality_rows):
        group = modality_rows[modality]
        by_modality.append(
            {
                "modality": modality,
                "count": len(group),
                "ragas_faithfulness": _metric_mean(group, "ragas_faithfulness"),
                "ragas_factual_correctness": _metric_mean(group, "ragas_factual_correctness"),
                "semantic_faithfulness": _metric_mean(group, "semantic_faithfulness"),
                "answer_length": mean(
                    len(str(row.get("observation", {}).get("answer") or "")) for row in group
                ),
            }
        )

    counts = Counter(item["primary_cause"] for item in low_cases)
    flag_counts = Counter(flag for item in low_cases for flag in item["diagnostic_flags"])
    all_diagnoses = [diagnose_case(row) for row in rows]
    low_all = [
        row
        for row in applicable
        if _below(metric_value(row, "ragas_faithfulness"), faithfulness_threshold)
    ]
    return {
        "source": str(source),
        "case_count": len(rows),
        "ragas_faithfulness_applicable_count": len(applicable),
        "ragas_faithfulness_not_applicable_count": len(rows) - len(applicable),
        "faithfulness_threshold": faithfulness_threshold,
        "low_faithfulness_count": len(low_all),
        "faithfulness_buckets": {
            "0": sum(metric_value(row, "ragas_faithfulness") == 0 for row in applicable),
            "(0,0.25]": sum(
                0 < (metric_value(row, "ragas_faithfulness") or 0) <= 0.25
                for row in applicable
            ),
            "(0.25,0.5)": sum(
                0.25 < (metric_value(row, "ragas_faithfulness") or 0) < 0.5
                for row in applicable
            ),
            "[0.5,0.75]": sum(
                0.5 <= (metric_value(row, "ragas_faithfulness") or 0) <= 0.75
                for row in applicable
            ),
            "(0.75,1]": sum(
                0.75 < (metric_value(row, "ragas_faithfulness") or 0) <= 1.0
                for row in applicable
            ),
        },
        "disagreement_counts": {
            "semantic_faithfulness_ge_0_95_and_ragas_lt_0_5": sum(
                _at_least(metric_value(row, "semantic_faithfulness"), 0.95)
                and _below(metric_value(row, "ragas_faithfulness"), 0.5)
                for row in applicable
            ),
            "project_accuracy_1_and_ragas_factual_lt_0_5": sum(
                _at_least(metric_value(row, "answer_accuracy"), 1.0)
                and _below(metric_value(row, "ragas_factual_correctness"), 0.5)
                for row in rows
            ),
            "project_accuracy_1_and_semantic_accuracy_lt_0_5": sum(
                _at_least(metric_value(row, "answer_accuracy"), 1.0)
                and _below(metric_value(row, "semantic_answer_accuracy"), 0.5)
                for row in rows
            ),
        },
        "by_modality": by_modality,
        "low_case_primary_causes": dict(counts),
        "low_case_flag_counts": dict(flag_counts),
        "quality_issue_counts": {
            "agent_runtime_termination": sum(
                diagnosis["primary_cause"] == "agent_runtime_termination"
                for diagnosis in all_diagnoses
            ),
            "generator_over_refusal": sum(
                diagnosis["primary_cause"] == "generator_over_refusal"
                for diagnosis in all_diagnoses
            ),
            "semantic_accuracy_failures": sum(
                _below(metric_value(row, "semantic_answer_accuracy"), 0.5)
                for row in rows
            ),
            "project_accuracy_false_positives": sum(
                _at_least(metric_value(row, "answer_accuracy"), 1.0)
                and _below(metric_value(row, "semantic_answer_accuracy"), 0.5)
                for row in rows
            ),
        },
        "low_cases": low_cases,
    }


def render_markdown(audit: Mapping[str, Any]) -> str:
    threshold = float(audit["faithfulness_threshold"])
    disagreements = audit["disagreement_counts"]
    buckets = audit["faithfulness_buckets"]
    issues = audit.get("quality_issue_counts", {})
    repair_targets_clear = all(
        int(issues.get(name, 0)) == 0
        for name in (
            "agent_runtime_termination",
            "generator_over_refusal",
            "semantic_accuracy_failures",
            "project_accuracy_false_positives",
        )
    )
    if repair_targets_clear:
        conclusion = [
            "本轮未发现代理提前终止、生成端错误拒答、语义答案失败或项目准确率误命中；"
            "这些修复目标已经清零。检索命中与语义评审结果稳定。",
            "剩余低分主要是 Semantic Judge 与 Ragas 的粒度分歧：语义评审认可主答案，"
            "但 Ragas 对短答案的原子陈述拆分仍可能给出 0 或 0.5。"
            "这些 case 应进入人工校准队列，不能自动视为真实幻觉。",
        ]
    else:
        conclusion = [
            "本轮仍检测到真实的代理提前终止、过度拒答、语义答案失败或项目准确率误命中。"
            "应先修复这些主答案问题，再解释 Ragas 与 Semantic Judge 的分歧。",
            "Ragas 低分不能全部归因于幻觉，也不能全部归因于评测器；"
            "需要结合逐例答案、检索上下文和三票语义评审判断。",
        ]
    lines = [
        "# Ragas 低分与评测分歧审计",
        "",
        f"数据源：`{audit['source']}`",
        "",
        "## 结论",
        "",
        *conclusion,
        "",
        "## 全量分布",
        "",
        f"- 总用例：{audit['case_count']}；Ragas Faithfulness 可评测："
        f"{audit['ragas_faithfulness_applicable_count']}；不适用："
        f"{audit['ragas_faithfulness_not_applicable_count']}。",
        f"- Faithfulness < {threshold:.2f}：{audit['low_faithfulness_count']}。",
        f"- Semantic Faithfulness >= 0.95 但 Ragas Faithfulness < 0.5："
        f"{disagreements['semantic_faithfulness_ge_0_95_and_ragas_lt_0_5']}。",
        f"- 项目 Answer Accuracy = 1 但 Ragas Factual Correctness < 0.5："
        f"{disagreements['project_accuracy_1_and_ragas_factual_lt_0_5']}。",
        f"- 项目 Answer Accuracy = 1 但 Semantic Accuracy < 0.5："
        f"{disagreements['project_accuracy_1_and_semantic_accuracy_lt_0_5']}（项目指标误命中风险）。",
        "",
        "| Ragas Faithfulness 区间 | 数量 |",
        "|---|---:|",
        *[f"| {name} | {count} |" for name, count in buckets.items()],
        "",
        "## 按格式对比",
        "",
        "| 格式 | N | Ragas Faithfulness | Ragas Factual | Semantic Faithfulness | 平均答案字符数 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for item in audit["by_modality"]:
        lines.append(
            f"| {item['modality']} | {item['count']} | "
            f"{_fmt(item['ragas_faithfulness'])} | {_fmt(item['ragas_factual_correctness'])} | "
            f"{_fmt(item['semantic_faithfulness'])} | {item['answer_length']:.1f} |"
        )

    lines.extend(
        [
            "",
            "格式间的 Ragas 分数仍有差异，但应结合 Semantic Faithfulness、答案长度与逐例理由判断。"
            "若 Semantic Faithfulness 已通过而 Ragas 仍低，优先检查原子答案拆分和参考答案契约，而不是直接认定生成错误。",
            "",
            "## 最低分样本诊断",
            "",
            "以下标签是用于缩小人工复核范围的启发式诊断，不替代人工裁决。完整答案、参考答案、检索上下文和评审理由见 `ragas_low_cases.jsonl`。",
            "",
            "| 排名 | Case | 格式 | Ragas Faith | Ragas Factual | Semantic Faith | Semantic Acc | 初步归因 |",
            "|---:|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for item in audit["low_cases"]:
        metrics = item["metrics"]
        lines.append(
            f"| {item['rank']} | `{item['case_id']}` | {item['modality']} | "
            f"{_fmt(metrics['ragas_faithfulness'])} | "
            f"{_fmt(metrics['ragas_factual_correctness'])} | "
            f"{_fmt(metrics['semantic_faithfulness'])} | "
            f"{_fmt(metrics['semantic_answer_accuracy'])} | {item['primary_cause_zh']} |"
        )

    lines.extend(["", "### 最低分样本归因计数", ""])
    for cause, count in sorted(
        audit["low_case_primary_causes"].items(), key=lambda item: (-item[1], item[0])
    ):
        lines.append(f"- {PRIMARY_CAUSE_LABELS.get(cause, cause)}：{count}")

    if repair_targets_clear:
        follow_up = [
            "## 后续建议",
            "",
            "1. 人工复核 Semantic Faithfulness 为 1、但 Ragas Faithfulness 低于 0.5 的分歧 case。",
            "2. 用至少 50 条双人标注样本校准 Ragas Faithfulness/Factual Correctness 与人工判断的一致率。",
            "3. Release 评审改用独立供应商；当前同供应商结果仅标记为 Nightly。",
        ]
    else:
        follow_up = [
            "## 修复优先级",
            "",
            "1. 先修复代理提前终止、错误拒答和语义答案失败。",
            "2. 修复项目 Answer Accuracy 误命中，拒答和否定必须先于关键词匹配。",
            "3. 再校准 Ragas 参考答案契约与人工评审一致率。",
        ]
    lines.extend(
        [
            "",
            *follow_up,
            "",
            "## 判读边界",
            "",
            "- Semantic Judge 倾向按主结论整体打分；Ragas Faithfulness 会拆解原子陈述，两者粒度不同。",
            "- `factual_reference_mismatch_risk` 只表示参考答案契约可能过窄，不能自动判定 Ragas 错误。",
            "- 最低 30 条是人工复核队列，不等同于 30 条真实失败。",
            "",
        ]
    )
    return "\n".join(lines)


def _metric_mean(rows: Sequence[Mapping[str, Any]], name: str) -> float | None:
    values = [value for row in rows if (value := metric_value(row, name)) is not None]
    return mean(values) if values else None


def _judge_reason(judge: Mapping[str, Any]) -> str:
    reasons = [str(item.get("reason") or "").strip() for item in judge.get("runs", [])]
    return next((reason for reason in reasons if reason), "")


def _contains_any(text: str, markers: Sequence[str]) -> bool:
    lowered = text.lower()
    return any(marker.lower() in lowered for marker in markers)


def _below(value: float | None, threshold: float) -> bool:
    return value is not None and value < threshold


def _at_least(value: float | None, threshold: float) -> bool:
    return value is not None and value >= threshold


def _fmt(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.3f}"


if __name__ == "__main__":
    raise SystemExit(main())
