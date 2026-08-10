# evaluation/prompt_eval_models.py — Prompt 离线评测数据模型
"""Phase 1: Prompt 版本离线评测报告和门禁结果数据结构。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class PromptEvalMetric:
    """单次评测的指标值。"""
    name: str
    value: float
    baseline_value: Optional[float] = None
    delta: Optional[float] = None
    delta_pct: Optional[float] = None
    passed: bool = True
    threshold: Optional[float] = None


@dataclass
class PromptEvalComparison:
    """与 baseline 版本的对比。"""
    baseline_version: str = ""
    judge_overall_delta: float = 0.0
    avg_latency_delta_pct: float = 0.0
    avg_tokens_delta_pct: float = 0.0
    regression_pass_rate_delta: float = 0.0


@dataclass
class PromptEvalReport:
    """单次 prompt 版本评测报告。"""
    agent: str
    prompt_version: str
    prompt_sha256: str
    git_sha: str = ""
    dataset: str = "doc/eval_cases"
    dataset_version: str = ""
    timestamp: str = ""
    metrics: Dict[str, float] = field(default_factory=dict)
    comparison: Optional[PromptEvalComparison] = None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "agent": self.agent,
            "prompt_version": self.prompt_version,
            "prompt_sha256": self.prompt_sha256,
            "git_sha": self.git_sha,
            "dataset": self.dataset,
            "dataset_version": self.dataset_version,
            "timestamp": self.timestamp,
            "metrics": dict(self.metrics),
        }
        if self.comparison is not None:
            d["comparison"] = {
                "baseline_version": self.comparison.baseline_version,
                "judge_overall_delta": self.comparison.judge_overall_delta,
                "avg_latency_delta_pct": self.comparison.avg_latency_delta_pct,
                "avg_tokens_delta_pct": self.comparison.avg_tokens_delta_pct,
                "regression_pass_rate_delta": self.comparison.regression_pass_rate_delta,
            }
        return d

    def save(self, path: str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str) -> "PromptEvalReport":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        comp = data.pop("comparison", None)
        report = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if comp:
            report.comparison = PromptEvalComparison(**comp)
        return report


@dataclass
class ReleaseGateResult:
    """发布门禁结果。"""
    agent: str
    prompt_version: str
    passed: bool
    checks: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    requires_manual_approval: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent": self.agent,
            "prompt_version": self.prompt_version,
            "passed": self.passed,
            "checks": self.checks,
            "errors": self.errors,
            "warnings": self.warnings,
            "requires_manual_approval": self.requires_manual_approval,
        }

    def save(self, path: str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
