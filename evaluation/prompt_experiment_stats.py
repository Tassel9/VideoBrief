# evaluation/prompt_experiment_stats.py — 实验统计分析
"""Phase 4: 样本量校验、p-value 计算、置信区间、晋升/回滚建议。"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class MetricStats:
    """单个指标的统计结果。"""
    name: str = ""
    control: float = 0.0
    treatment: float = 0.0
    delta: float = 0.0
    p_value: float = 1.0
    confidence_interval: List[float] = field(default_factory=lambda: [0.0, 0.0])
    significant: bool = False
    worse: bool = False


@dataclass
class ExperimentAnalysis:
    """实验分析结果。"""
    experiment_id: str = ""
    status: str = "analyzed"
    samples: Dict[str, int] = field(default_factory=lambda: {"control": 0, "treatment": 0})
    primary_metric: Optional[MetricStats] = None
    guardrails: List[MetricStats] = field(default_factory=list)
    recommendation: str = "insufficient_data"

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "experiment_id": self.experiment_id,
            "status": self.status,
            "samples": dict(self.samples),
            "recommendation": self.recommendation,
        }
        if self.primary_metric is not None:
            d["primary_metric"] = {
                "name": self.primary_metric.name,
                "control": self.primary_metric.control,
                "treatment": self.primary_metric.treatment,
                "delta": self.primary_metric.delta,
                "p_value": self.primary_metric.p_value,
                "confidence_interval": self.primary_metric.confidence_interval,
                "significant": self.primary_metric.significant,
            }
        if self.guardrails:
            d["guardrails"] = [
                {
                    "name": g.name,
                    "control": g.control,
                    "treatment": g.treatment,
                    "p_value": g.p_value,
                    "worse": g.worse,
                }
                for g in self.guardrails
            ]
        return d


def _z_test_p_value(p1: float, n1: int, p2: float, n2: int) -> float:
    """双比例 z-test 的 p-value（近似）。"""
    if n1 == 0 or n2 == 0:
        return 1.0
    p_pool = (p1 * n1 + p2 * n2) / (n1 + n2)
    if p_pool <= 0 or p_pool >= 1:
        return 1.0
    se = math.sqrt(p_pool * (1 - p_pool) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0
    z = (p2 - p1) / se
    # 正态近似 p-value（双尾）
    return 2 * (1 - _normal_cdf(abs(z)))


def _normal_cdf(x: float) -> float:
    """标准正态分布 CDF 近似。"""
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def analyze_experiment(
    experiment_id: str,
    events_path: str,
    *,
    min_samples_per_variant: int = 1000,
    primary_metric_name: str = "critic_pass_rate",
    guardrail_names: Optional[List[str]] = None,
) -> ExperimentAnalysis:
    """分析实验事件 JSONL，返回分析结果。"""
    path = Path(events_path)
    if not path.exists():
        return ExperimentAnalysis(
            experiment_id=experiment_id,
            status="no_data",
            recommendation="insufficient_data",
        )

    # 读取事件
    control_events: List[Dict] = []
    treatment_events: List[Dict] = []
    for line in path.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if evt.get("experiment_id") != experiment_id:
            continue
        if evt.get("variant") == "control":
            control_events.append(evt)
        elif evt.get("variant") == "treatment":
            treatment_events.append(evt)

    n_control = len(control_events)
    n_treatment = len(treatment_events)

    analysis = ExperimentAnalysis(
        experiment_id=experiment_id,
        samples={"control": n_control, "treatment": n_treatment},
    )

    # 样本量不足
    if n_control < min_samples_per_variant or n_treatment < min_samples_per_variant:
        analysis.recommendation = "insufficient_samples"
        return analysis

    # 主指标
    if primary_metric_name == "critic_pass_rate":
        c_pass = sum(1 for e in control_events if e.get("critic_passed", False))
        t_pass = sum(1 for e in treatment_events if e.get("critic_passed", False))
        c_rate = c_pass / n_control if n_control else 0
        t_rate = t_pass / n_treatment if n_treatment else 0
        p_val = _z_test_p_value(c_rate, n_control, t_rate, n_treatment)
        se = math.sqrt(c_rate * (1 - c_rate) / n_control + t_rate * (1 - t_rate) / n_treatment)
        ci_low = (t_rate - c_rate) - 1.96 * se
        ci_high = (t_rate - c_rate) + 1.96 * se

        analysis.primary_metric = MetricStats(
            name=primary_metric_name,
            control=c_rate,
            treatment=t_rate,
            delta=t_rate - c_rate,
            p_value=p_val,
            confidence_interval=[ci_low, ci_high],
            significant=p_val < 0.05,
        )

    # guardrail 指标
    guardrail_names = guardrail_names or ["latency_ms", "avg_tokens"]
    for g_name in guardrail_names:
        if g_name == "latency_ms":
            c_vals = [e.get("latency_ms", 0) for e in control_events if e.get("latency_ms")]
            t_vals = [e.get("latency_ms", 0) for e in treatment_events if e.get("latency_ms")]
            c_avg = sum(c_vals) / len(c_vals) if c_vals else 0
            t_avg = sum(t_vals) / len(t_vals) if t_vals else 0
            # 简单 t-test 近似
            from math import sqrt
            c_var = sum((v - c_avg) ** 2 for v in c_vals) / max(len(c_vals) - 1, 1) if len(c_vals) > 1 else 0
            t_var = sum((v - t_avg) ** 2 for v in t_vals) / max(len(t_vals) - 1, 1) if len(t_vals) > 1 else 0
            se_diff = sqrt(c_var / max(len(c_vals), 1) + t_var / max(len(t_vals), 1))
            t_stat = (t_avg - c_avg) / se_diff if se_diff > 0 else 0
            df = len(c_vals) + len(t_vals) - 2
            p_val = 2 * (1 - _normal_cdf(abs(t_stat))) if se_diff > 0 else 1.0
            analysis.guardrails.append(MetricStats(
                name=g_name,
                control=c_avg,
                treatment=t_avg,
                delta=t_avg - c_avg,
                p_value=p_val,
                worse=t_avg > c_avg and p_val < 0.05,
            ))

    # 晋升/回滚建议
    if analysis.primary_metric and analysis.primary_metric.significant:
        if analysis.primary_metric.delta > 0:
            guardrail_failed = any(g.worse for g in analysis.guardrails)
            analysis.recommendation = "promote" if not guardrail_failed else "guardrail_violation"
        else:
            analysis.recommendation = "rollback"
    else:
        analysis.recommendation = "inconclusive"

    return analysis
