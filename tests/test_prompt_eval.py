# tests/test_prompt_eval.py — Prompt 离线评测单元测试
"""Phase 1: 离线评测模型、报告生成和 CLI 测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from evaluation.prompt_eval_models import (
    PromptEvalComparison,
    PromptEvalReport,
    PromptEvalMetric,
    ReleaseGateResult,
)
from evaluation.prompt_eval_runner import PromptEvalRunner


class TestPromptEvalModels(unittest.TestCase):
    """Prompt 评测数据模型测试。"""

    def test_report_roundtrip(self):
        """报告 JSON 序列化/反序列化一致性。"""
        report = PromptEvalReport(
            agent="critic",
            prompt_version="1.1.0",
            prompt_sha256="abc123",
            git_sha="commit-sha",
            dataset="doc/eval_cases",
            dataset_version="2026-06-25",
            timestamp="2026-06-25T00:00:00+08:00",
            metrics={
                "format_valid_rate": 0.98,
                "judge_overall": 0.86,
                "avg_latency_ms": 1200.0,
                "avg_tokens": 900.0,
                "regression_pass_rate": 0.96,
            },
            comparison=PromptEvalComparison(
                baseline_version="1.0.0",
                judge_overall_delta=0.02,
                avg_latency_delta_pct=0.04,
                avg_tokens_delta_pct=-0.01,
                regression_pass_rate_delta=0.01,
            ),
        )

        d = report.to_dict()
        self.assertEqual(d["agent"], "critic")
        self.assertEqual(d["prompt_version"], "1.1.0")
        self.assertEqual(d["metrics"]["judge_overall"], 0.86)
        self.assertEqual(d["comparison"]["baseline_version"], "1.0.0")

        # 保存和重新加载
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test_report.json"
            report.save(str(path))
            loaded = PromptEvalReport.load(str(path))
            self.assertEqual(loaded.agent, report.agent)
            self.assertEqual(loaded.prompt_sha256, report.prompt_sha256)
            self.assertEqual(loaded.metrics["judge_overall"], 0.86)
            self.assertIsNotNone(loaded.comparison)
            self.assertEqual(loaded.comparison.baseline_version, "1.0.0")

    def test_report_without_comparison(self):
        """不含对比信息的报告。"""
        report = PromptEvalReport(
            agent="general",
            prompt_version="1.0.0",
            prompt_sha256="def456",
            metrics={"judge_overall": 0.80},
        )
        d = report.to_dict()
        self.assertNotIn("comparison", d)

    def test_metric_defaults(self):
        """指标默认值。"""
        m = PromptEvalMetric(name="judge_overall", value=0.85)
        self.assertTrue(m.passed)
        self.assertIsNone(m.baseline_value)
        self.assertIsNone(m.delta)

    def test_release_gate_result(self):
        """发布门禁结果序列化。"""
        result = ReleaseGateResult(
            agent="critic",
            prompt_version="1.1.0",
            passed=True,
            checks=[
                {"name": "semver", "passed": True},
                {"name": "eval_report_exists", "passed": True},
            ],
            warnings=["延迟超过 baseline 5%"],
            requires_manual_approval=False,
        )
        d = result.to_dict()
        self.assertTrue(d["passed"])
        self.assertEqual(len(d["checks"]), 2)
        self.assertEqual(len(d["warnings"]), 1)

    def test_release_gate_save_load(self):
        """门禁结果保存和加载。"""
        result = ReleaseGateResult(
            agent="critic",
            prompt_version="1.1.0",
            passed=False,
            errors=["regression_pass_rate 低于 95%"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate_result.json"
            result.save(str(path))
            loaded = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertFalse(loaded["passed"])
            self.assertEqual(len(loaded["errors"]), 1)


class TestPromptEvalRunner(unittest.TestCase):
    """Prompt 评测运行器测试。"""

    def test_dry_run_does_not_write_files(self):
        """dry_run 模式不写文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            prompts_dir = Path(tmp) / "prompts"
            prompts_dir.mkdir()
            (prompts_dir / "critic.yaml").write_text(
                """versions:
  - version: "v1.0"
    date: "2026-06-10"
    changelog: "test"
    template: "CRITIC_PROMPT"
""",
                encoding="utf-8",
            )
            reports_dir = Path(tmp) / "reports"
            reports_dir.mkdir()

            runner = PromptEvalRunner(
                prompts_dir=str(prompts_dir),
                reports_dir=str(reports_dir),
                dry_run=True,
            )
            report = runner.run("critic", "v1.0")

            self.assertEqual(report.agent, "critic")
            self.assertEqual(report.prompt_version, "v1.0")
            self.assertEqual(len(report.prompt_sha256), 64)
            # dry_run 不写文件
            self.assertEqual(len(list(reports_dir.glob("*.json"))), 0)

    def test_run_with_compare(self):
        """含基线对比的评测。"""
        with tempfile.TemporaryDirectory() as tmp:
            prompts_dir = Path(tmp) / "prompts"
            prompts_dir.mkdir()
            (prompts_dir / "critic.yaml").write_text(
                """versions:
  - version: "v1.0"
    date: "2026-06-10"
    changelog: "v1"
    template: "V1_PROMPT"
  - version: "v1.1"
    date: "2026-06-20"
    changelog: "v1.1"
    template: "V1_1_PROMPT"
""",
                encoding="utf-8",
            )
            reports_dir = Path(tmp) / "reports"
            reports_dir.mkdir()

            runner = PromptEvalRunner(
                prompts_dir=str(prompts_dir),
                reports_dir=str(reports_dir),
                dry_run=True,
            )
            report = runner.run("critic", "v1.1", compare_version="v1.0")

            self.assertIsNotNone(report.comparison)
            self.assertEqual(report.comparison.baseline_version, "v1.0")

    def test_all_agents_dry_run(self):
        """--all --dry-run 不崩溃。"""
        with tempfile.TemporaryDirectory() as tmp:
            prompts_dir = Path(tmp) / "prompts"
            prompts_dir.mkdir()
            for agent in ("critic", "general", "supervisor"):
                (prompts_dir / f"{agent}.yaml").write_text(
                    f"""versions:
  - version: "v1.0"
    date: "2026-06-10"
    changelog: "test"
    template: "{agent.upper()}_PROMPT"
""",
                    encoding="utf-8",
                )

            runner = PromptEvalRunner(
                prompts_dir=str(prompts_dir),
                reports_dir=str(tmp),
                dry_run=True,
            )
            from agents.prompt_registry import PromptRegistry
            registry = PromptRegistry(prompts_dir=str(prompts_dir), strict=False)
            for agent in registry.list_agents():
                report = runner.run(agent, "latest")
                self.assertEqual(report.agent, agent)
                self.assertGreater(len(report.prompt_sha256), 0)
