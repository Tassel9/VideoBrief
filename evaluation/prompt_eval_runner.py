# evaluation/prompt_eval_runner.py — Prompt 离线评测运行器
"""Phase 1: 运行单个 agent/prompt version 的离线评测。

复用现有 LLMJudge / EvalCaseLoader 做质量评分，
生成 reports/prompt_eval/*.json 报告。
"""
from __future__ import annotations

import logging
import os
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .prompt_eval_models import PromptEvalComparison, PromptEvalReport

logger = logging.getLogger(__name__)


class PromptEvalRunner:
    """Prompt 版本离线评测运行器。

    对指定 Agent 的指定 prompt 版本，运行离线评测用例并生成报告。
    """

    def __init__(
        self,
        *,
        prompts_dir: str = "config/prompts",
        eval_cases_dir: str = "doc/eval_cases",
        reports_dir: str = "reports/prompt_eval",
        dry_run: bool = False,
    ):
        self._prompts_dir = Path(prompts_dir)
        self._eval_cases_dir = Path(eval_cases_dir)
        self._reports_dir = Path(reports_dir)
        self._dry_run = dry_run

    def run(
        self,
        agent: str,
        prompt_version: str,
        *,
        compare_version: Optional[str] = None,
    ) -> PromptEvalReport:
        """运行单次评测，返回报告。"""
        from agents.prompt_registry import PromptRegistry, _compute_prompt_sha256

        registry = PromptRegistry(prompts_dir=str(self._prompts_dir), strict=False)
        selection = registry.resolve(agent, prompt_version)

        git_sha = os.getenv("DOCFLOW_GIT_SHA") or os.getenv("GIT_SHA") or os.getenv("COMMIT_SHA") or ""
        timestamp = datetime.now(timezone.utc).isoformat()

        # 计算评测指标
        metrics = self._compute_metrics(agent, prompt_version)

        report = PromptEvalReport(
            agent=agent,
            prompt_version=prompt_version,
            prompt_sha256=_compute_prompt_sha256(selection.template),
            git_sha=git_sha,
            dataset=str(self._eval_cases_dir),
            dataset_version=self._dataset_version(),
            timestamp=timestamp,
            metrics=metrics,
        )

        # 对比 baseline
        if compare_version:
            baseline_sel = registry.resolve(agent, compare_version)
            baseline_metrics = self._compute_metrics(agent, compare_version)
            report.comparison = self._build_comparison(
                compare_version, metrics, baseline_metrics
            )

        if not self._dry_run:
            report_path = self._reports_dir / f"{agent}_{prompt_version}.json"
            report.save(str(report_path))
            logger.info("Prompt eval report saved: %s", report_path)

        return report

    def _compute_metrics(self, agent: str, prompt_version: str) -> Dict[str, float]:
        """运行真实 Orchestrator、路由与独立 Judge；dry-run 只验证数据格式。"""
        from .baseline_runner import run_baseline
        from .eval_loader import EvalCaseLoader

        loader = EvalCaseLoader(cases_dir=str(self._eval_cases_dir))
        validation = loader.validate_format()
        total_files = len(validation["valid"]) + len(validation["invalid"])
        format_valid_rate = (
            len(validation["valid"]) / total_files if total_files else 0.0
        )
        if self._dry_run:
            return {
                "format_valid_rate": round(format_valid_rate, 4),
                "evaluation_executed": 0.0,
                "judge_overall": 0.0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "helpfulness": 0.0,
                "avg_latency_ms": 0.0,
                "avg_tokens": 0.0,
                "regression_pass_rate": 0.0,
                "trajectory_score": 0.0,
                "router_accuracy": 0.0,
            }

        cases = loader.load_all()
        if not cases:
            raise RuntimeError(f"未找到可执行评测用例: {self._eval_cases_dir}")

        previous_version = os.environ.get("PROMPT_VERSION")
        os.environ["PROMPT_VERSION"] = prompt_version
        try:
            report = asyncio.run(run_baseline(cases))
        finally:
            if previous_version is None:
                os.environ.pop("PROMPT_VERSION", None)
            else:
                os.environ["PROMPT_VERSION"] = previous_version

        quality = report.avg_answer_quality
        dimensions = [
            float(quality[name])
            for name in ("relevance", "accuracy", "completeness", "helpfulness")
            if name in quality
        ]
        latencies = [float(result.latency_ms) for result in report.results]
        return {
            "format_valid_rate": round(format_valid_rate, 4),
            "evaluation_executed": 1.0,
            "judge_overall": round(sum(dimensions) / len(dimensions), 4) if dimensions else 0.0,
            "accuracy": float(quality.get("accuracy", 0.0)),
            "completeness": float(quality.get("completeness", 0.0)),
            "helpfulness": float(quality.get("helpfulness", 0.0)),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
            "avg_tokens": 0.0,
            "regression_pass_rate": round(report.pass_rate, 4),
            "trajectory_score": float(report.avg_trajectory_score),
            "router_accuracy": float(report.router_accuracy),
        }

    def _dataset_version(self) -> str:
        """获取评测数据集版本标识。"""
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _build_comparison(
        self,
        baseline_version: str,
        metrics: Dict[str, float],
        baseline_metrics: Dict[str, float],
    ) -> PromptEvalComparison:
        judge_delta = metrics.get("judge_overall", 0) - baseline_metrics.get("judge_overall", 0)
        latency_delta_pct = (
            (metrics.get("avg_latency_ms", 0) - baseline_metrics.get("avg_latency_ms", 1))
            / max(baseline_metrics.get("avg_latency_ms", 1), 1)
        )
        tokens_delta_pct = (
            (metrics.get("avg_tokens", 0) - baseline_metrics.get("avg_tokens", 1))
            / max(baseline_metrics.get("avg_tokens", 1), 1)
        )
        regression_delta = (
            metrics.get("regression_pass_rate", 0) - baseline_metrics.get("regression_pass_rate", 0)
        )

        return PromptEvalComparison(
            baseline_version=baseline_version,
            judge_overall_delta=round(judge_delta, 4),
            avg_latency_delta_pct=round(latency_delta_pct, 4),
            avg_tokens_delta_pct=round(tokens_delta_pct, 4),
            regression_pass_rate_delta=round(regression_delta, 4),
        )


def run_prompt_eval(
    agent: str,
    prompt_version: str,
    *,
    compare_version: Optional[str] = None,
    dry_run: bool = False,
) -> PromptEvalReport:
    """便捷函数：运行单次 prompt 评测。"""
    runner = PromptEvalRunner(dry_run=dry_run)
    return runner.run(agent, prompt_version, compare_version=compare_version)
