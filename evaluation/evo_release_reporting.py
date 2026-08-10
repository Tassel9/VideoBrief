"""Fail-closed EvoRAG/EvoMemory Release report rendering and selection."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple


@dataclass(frozen=True)
class MetricGate:
    key: str
    label: str
    current: str
    target: str
    direction: str
    threshold: Optional[float] = None


GATES: Tuple[MetricGate, ...] = (
    MetricGate("recall_at_5", "R-SE00 Recall@5", "0.990", ">= max(Control-1pp, 0.97)", "dynamic_recall"),
    MetricGate("precision_at_5", "R-SE00 Precision@5", "0.242", ">= 0.35", "min", 0.35),
    MetricGate("context_precision_at_5", "Context Precision@5", "0.298", ">= 0.40", "min", 0.40),
    MetricGate("precision_at_returned", "Precision@returned", "N/A", ">= 0.60", "min", 0.60),
    MetricGate("context_precision_at_returned", "Context Precision@returned", "N/A", ">= 0.60", "min", 0.60),
    MetricGate("refusal_accuracy", "Refusal Accuracy", "0.625", ">= 0.90", "min", 0.90),
    MetricGate("paired_macro_delta", "Paired 宏平均提升", "+0.78pp", ">= +2pp", "min", 0.02),
    MetricGate("paired_bootstrap_ci_low", "Paired Bootstrap CI 下界", "+0.34pp", "> 0", "positive"),
    MetricGate("memory_precision_at_3", "Agent Memory Precision@3", "待测", ">= 0.70", "min", 0.70),
    MetricGate("latest_state_accuracy", "最新状态选择准确率", "待测", ">= 0.85", "min", 0.85),
    MetricGate("stale_memory_suppression", "过期记忆抑制率", "待测", ">= 0.90", "min", 0.90),
    MetricGate("order_gain", "正确顺序相对打乱顺序增益", "待测", ">= 10pp", "min", 0.10),
    MetricGate("longmemeval_relative_gain", "LongMemEval 总体准确率增益", "待测", ">= +5pp", "min", 0.05),
    MetricGate("evo_service_p95_ms", "Evo 服务暖机后 P95", "待测", "<= 3000ms", "max", 3000.0),
    MetricGate("e2e_p95_growth", "端到端 P95 增长", "待测", "<= 20%", "max", 0.20),
    MetricGate("cost_growth", "端到端成本增长", "待测", "<= 20%", "max", 0.20),
    MetricGate("top5_jaccard", "Top-K 重复稳定性", "待测", ">= 0.95", "min", 0.95),
    MetricGate("scope_partition_leakage", "Scope/partition leakage", "0", "= 0", "zero"),
)


def evaluate_candidate(
    metrics: Mapping[str, Any],
    control: Mapping[str, Any],
) -> Dict[str, bool]:
    results: Dict[str, bool] = {}
    for gate in GATES:
        raw = metrics.get(gate.key)
        if raw is None:
            results[gate.key] = False
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            results[gate.key] = False
            continue
        if gate.direction == "min":
            results[gate.key] = value >= float(gate.threshold)
        elif gate.direction == "max":
            results[gate.key] = value <= float(gate.threshold)
        elif gate.direction == "positive":
            results[gate.key] = value > 0.0
        elif gate.direction == "zero":
            results[gate.key] = value == 0.0
        elif gate.direction == "dynamic_recall":
            control_recall = control.get("recall_at_5")
            if control_recall is None:
                results[gate.key] = False
            else:
                results[gate.key] = value >= max(float(control_recall) - 0.01, 0.97)
        else:
            results[gate.key] = False
    return results


def select_candidate(payload: Mapping[str, Any]) -> Tuple[str, Dict[str, Dict[str, bool]]]:
    control = dict((payload.get("control") or {}).get("metrics") or {})
    candidates = payload.get("candidates") or {}
    evaluations: Dict[str, Dict[str, bool]] = {}
    passing: List[str] = []
    for label in ("0.8B", "4B"):
        run = candidates.get(label) or {}
        metrics = dict(run.get("metrics") or {})
        evaluations[label] = evaluate_candidate(metrics, control)
        if metrics and all(evaluations[label].values()):
            passing.append(label)
    if "0.8B" in passing and "4B" in passing:
        small_quality = float((candidates["0.8B"].get("metrics") or {}).get("quality_macro") or 0.0)
        large_quality = float((candidates["4B"].get("metrics") or {}).get("quality_macro") or 0.0)
        return ("4B" if large_quality - small_quality >= 0.02 - 1e-12 else "0.8B"), evaluations
    if "0.8B" in passing:
        return "0.8B", evaluations
    if "4B" in passing:
        return "4B", evaluations
    return "blocked", evaluations


def _display(value: Any) -> str:
    if value is None or value == "":
        return "未测"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _display_gate(gate: MetricGate, value: Any) -> str:
    if value is None or value == "":
        return "未测"
    if not isinstance(value, (int, float)):
        return str(value)
    if gate.key in {
        "paired_macro_delta", "paired_bootstrap_ci_low", "order_gain",
        "longmemeval_relative_gain", "e2e_p95_growth", "cost_growth",
    }:
        return f"{float(value) * 100:+.2f}pp"
    if gate.key == "evo_service_p95_ms":
        return f"{float(value):.1f}ms"
    if gate.key == "scope_partition_leakage":
        return str(int(value))
    return f"{float(value):.4f}"


def render_markdown(payload: Mapping[str, Any]) -> str:
    control = dict((payload.get("control") or {}).get("metrics") or {})
    candidates = payload.get("candidates") or {}
    selected, evaluations = select_candidate(payload)
    selected_metrics = (
        dict((candidates.get(selected) or {}).get("metrics") or {})
        if selected in {"0.8B", "4B"} else {}
    )
    lines = [
        "# DocFlow EvoRAG + EvoMemory 冻结评测报告",
        "",
        f"- 报告状态：`{payload.get('status') or 'not_run'}`",
        f"- 最终 Candidate：`{selected}`",
        f"- 真实查询冻结状态：`{payload.get('real_query_freeze_status') or 'missing'}`",
        "- 说明：目标值不会自动写入实测列；缺失实测或任一硬门禁失败时选择结果为 blocked。",
        "",
        "| 指标 | Control | 目标 | 0.8B实测 | 4B实测 | 最终Candidate | 是否过门禁 |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for gate in GATES:
        small = dict((candidates.get("0.8B") or {}).get("metrics") or {}).get(gate.key)
        large = dict((candidates.get("4B") or {}).get("metrics") or {}).get(gate.key)
        if selected in evaluations:
            passed = "是" if evaluations[selected].get(gate.key) else "否"
        else:
            passed = "未测"
        lines.append(
            f"| {gate.label} | {_display_gate(gate, control.get(gate.key, gate.current))} | {gate.target} | "
            f"{_display_gate(gate, small)} | {_display_gate(gate, large)} | "
            f"{_display_gate(gate, selected_metrics.get(gate.key))} | {passed} |"
        )
    lines.extend([
        "",
        "## 发布边界",
        "",
        "工程完成、离线门禁通过、Shadow 通过和生产启用必须分列。只有冻结真实查询、LongMemEval、独立 Judge、人工复核、7 天且不少于 1000 次 Shadow，以及 5% → 25% → 100% Canary 全部完成后，才允许将状态改为生产启用。",
        "",
        "## 项目亮点",
        "",
    ])
    signatures = payload.get("release_signatures") or {}
    highlight_ready = (
        selected in {"0.8B", "4B"}
        and payload.get("status") == "production_enabled"
        and payload.get("real_query_freeze_status") == "frozen"
        and all(bool(signatures.get(key)) for key in ("independent_judge", "human_review", "release_ledger"))
        and selected_metrics.get("recall_at_5") is not None
        and selected_metrics.get("precision_at_5") is not None
        and selected_metrics.get("stale_memory_error_reduction") is not None
    )
    if highlight_ready:
        lines.append(
            "基于 EvoEmbedding 构建文档与 Agent Memory 的时序感知二阶段重排，"
            f"在 Recall@5 保持不低于 {float(selected_metrics['recall_at_5']):.3f} 的情况下，"
            f"将 Precision@5 从 24.2% 提升至 {float(selected_metrics['precision_at_5']) * 100:.1f}%，"
            f"并将过期记忆误召回降低 {float(selected_metrics['stale_memory_error_reduction']) * 100:.1f}%。"
        )
    else:
        lines.append("未生成：只能从已冻结且全部签署的实测报告自动生成 X/Y/Z。")
    return "\n".join(lines) + "\n"
