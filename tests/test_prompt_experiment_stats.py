# tests/test_prompt_experiment_stats.py — 实验统计检验单元测试
"""Phase 4: 样本量校验、p-value、晋升/回滚建议测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from evaluation.prompt_experiment_stats import (
    ExperimentAnalysis,
    MetricStats,
    _z_test_p_value,
    _normal_cdf,
    analyze_experiment,
)


class TestZTest(unittest.TestCase):

    def test_z_test_equal(self):
        """相等比例 → p 接近 1。"""
        p = _z_test_p_value(0.5, 1000, 0.5, 1000)
        self.assertAlmostEqual(p, 1.0, places=3)

    def test_z_test_significant(self):
        """显著差异 → p < 0.05。"""
        p = _z_test_p_value(0.50, 1000, 0.60, 1000)
        self.assertLess(p, 0.05)

    def test_z_test_small_sample(self):
        """小样本 → p 更大。"""
        p = _z_test_p_value(0.50, 50, 0.60, 50)
        self.assertGreater(p, 0.05)

    def test_z_test_zero_sample(self):
        """零样本 → p = 1.0。"""
        p = _z_test_p_value(0.5, 0, 0.5, 100)
        self.assertEqual(p, 1.0)


class TestExperimentAnalysis(unittest.TestCase):

    def _write_events(self, events_dir: Path, experiment_id: str, events: list) -> str:
        events_dir.mkdir(parents=True, exist_ok=True)
        path = events_dir / "events_20260625.jsonl"
        with open(path, "w", encoding="utf-8") as f:
            for evt in events:
                evt.setdefault("experiment_id", experiment_id)
                f.write(json.dumps(evt, ensure_ascii=False) + "\n")
        return str(path)

    def test_no_data_insufficient(self):
        """无数据 → insufficient_data。"""
        with tempfile.TemporaryDirectory() as tmp:
            events_dir = Path(tmp) / "events"
            events_path = self._write_events(events_dir, "exp1", [])
            analysis = analyze_experiment("exp1", events_path, min_samples_per_variant=100)
            self.assertEqual(analysis.recommendation, "insufficient_samples")

    def test_insufficient_samples(self):
        """样本量不足 → insufficient_samples。"""
        with tempfile.TemporaryDirectory() as tmp:
            events_dir = Path(tmp) / "events"
            events = []
            for i in range(50):
                events.append({"variant": "control", "critic_passed": True, "latency_ms": 100})
                events.append({"variant": "treatment", "critic_passed": True, "latency_ms": 100})
            events_path = self._write_events(events_dir, "exp1", events)
            analysis = analyze_experiment("exp1", events_path, min_samples_per_variant=1000)
            self.assertEqual(analysis.recommendation, "insufficient_samples")

    def test_significant_improvement_promote(self):
        """主指标显著提升 + guardrail 无恶化 → promote。"""
        with tempfile.TemporaryDirectory() as tmp:
            events_dir = Path(tmp) / "events"
            events = []
            for i in range(1000):
                events.append({"variant": "control", "critic_passed": i < 900, "latency_ms": 100})
                events.append({"variant": "treatment", "critic_passed": i < 950, "latency_ms": 105})
            events_path = self._write_events(events_dir, "exp1", events)
            analysis = analyze_experiment("exp1", events_path, min_samples_per_variant=100,
                                          primary_metric_name="critic_pass_rate")
            self.assertEqual(analysis.recommendation, "promote")
            self.assertTrue(analysis.primary_metric.significant)

    def test_guardrail_violation_blocks_promote(self):
        """即使主指标提升，guardrail 显著恶化 → guardrail_violation。"""
        with tempfile.TemporaryDirectory() as tmp:
            events_dir = Path(tmp) / "events"
            events = []
            import random
            rng = random.Random(42)
            for i in range(1000):
                # control: latency ~100ms with small variance
                # treatment: latency ~200ms with small variance
                events.append({
                    "variant": "control",
                    "critic_passed": i < 900,
                    "latency_ms": 100 + rng.gauss(0, 5),
                })
                events.append({
                    "variant": "treatment",
                    "critic_passed": i < 950,
                    "latency_ms": 200 + rng.gauss(0, 5),
                })
            events_path = self._write_events(events_dir, "exp1", events)
            analysis = analyze_experiment("exp1", events_path, min_samples_per_variant=100,
                                          primary_metric_name="critic_pass_rate",
                                          guardrail_names=["latency_ms"])
            # treatment latency significantly worse
            self.assertIn(analysis.recommendation, ("guardrail_violation", "inconclusive"))

    def test_analysis_to_dict(self):
        """分析结果序列化。"""
        analysis = ExperimentAnalysis(
            experiment_id="exp1",
            samples={"control": 1000, "treatment": 1000},
            primary_metric=MetricStats(name="critic_pass_rate", control=0.9, treatment=0.94,
                                       delta=0.04, p_value=0.001, significant=True),
            recommendation="promote",
        )
        d = analysis.to_dict()
        self.assertEqual(d["experiment_id"], "exp1")
        self.assertEqual(d["primary_metric"]["name"], "critic_pass_rate")
        self.assertEqual(d["recommendation"], "promote")

    def test_normal_cdf(self):
        """正态 CDF 基本性质。"""
        self.assertAlmostEqual(_normal_cdf(0), 0.5, places=3)
        self.assertGreater(_normal_cdf(2), 0.97)
        self.assertLess(_normal_cdf(-2), 0.03)
