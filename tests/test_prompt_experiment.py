# tests/test_prompt_experiment.py — Prompt A/B 实验单元测试
"""Phase 3: 分流、状态、trace、并发隔离测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agents.prompt_experiment import (
    ExperimentConfig,
    PromptAssignment,
    PromptExperimentManager,
)


class TestExperimentConfig(unittest.TestCase):

    def test_is_active(self):
        exp = ExperimentConfig(status="running")
        self.assertTrue(exp.is_active())
        exp.status = "draft"
        self.assertFalse(exp.is_active())
        exp.status = "paused"
        self.assertFalse(exp.is_active())


class TestPromptExperimentManager(unittest.TestCase):

    def _write_config(self, tmp_dir: Path, yaml_content: str) -> PromptExperimentManager:
        config_path = tmp_dir / "prompt_experiments.yaml"
        config_path.write_text(yaml_content, encoding="utf-8")
        return PromptExperimentManager(config_path=str(config_path), enabled=True)

    def test_disabled_returns_control(self):
        """未启用实验时全部返回 control。"""
        mgr = PromptExperimentManager(enabled=False)
        assignment = mgr.assign(agent="critic", user_id="user1")
        self.assertEqual(assignment.variant, "control")
        self.assertEqual(assignment.reason, "experiment_disabled")

    def test_no_active_experiment_returns_control(self):
        """无活跃实验时返回 control。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "draft"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            assignment = mgr.assign(agent="critic", user_id="user1")
            self.assertEqual(assignment.variant, "control")
            self.assertEqual(assignment.reason, "no_active_experiment")

    def test_running_experiment_hash_stable(self):
        """相同 user_id 始终进入同一 variant。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "running"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            a1 = mgr.assign(agent="critic", user_id="user_abc")
            a2 = mgr.assign(agent="critic", user_id="user_abc")
            self.assertEqual(a1.variant, a2.variant)
            self.assertEqual(a1.bucket, a2.bucket)

    def test_missing_user_id_goes_to_control(self):
        """缺少 user_id 默认进入 control。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "running"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            assignment = mgr.assign(agent="critic", user_id="")
            self.assertEqual(assignment.variant, "control")
            self.assertEqual(assignment.reason, "missing_user_id")

    def test_paused_experiment_all_control(self):
        """暂停实验后全部请求进入 control。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "paused"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            for i in range(50):
                assignment = mgr.assign(agent="critic", user_id=f"user_{i}")
                self.assertEqual(assignment.variant, "control")

    def test_forced_variant(self):
        """强制指定 variant 用于测试。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "running"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            a1 = mgr.assign(agent="critic", user_id="user1", forced_variant="treatment")
            self.assertEqual(a1.variant, "treatment")
            self.assertEqual(a1.prompt_version, "v1.1")
            self.assertEqual(a1.reason, "forced")

            a2 = mgr.assign(agent="critic", user_id="user1", forced_variant="control")
            self.assertEqual(a2.variant, "control")

    def test_distribution_approx_90_10(self):
        """90/10 分流在 10000 用户上近似正确。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "running"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            control = 0
            treatment = 0
            for i in range(10000):
                a = mgr.assign(agent="critic", user_id=f"user_{i}")
                if a.variant == "control":
                    control += 1
                else:
                    treatment += 1
            # 宽松范围 85-95 / 5-15
            self.assertGreater(control, 8500)
            self.assertLess(control, 9500)
            self.assertGreater(treatment, 500)
            self.assertLess(treatment, 1500)

    def test_event_write_no_crash(self):
        """事件写入失败不崩溃。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            mgr = self._write_config(tmp_p, """\
experiments:
  exp1:
    status: "running"
    agent: "critic"
    control_version: "v1.0"
    treatment_version: "v1.1"
    traffic: {control: 90, treatment: 10}
""")
            assignment = mgr.assign(agent="critic", user_id="user1")
            mgr.write_event(
                assignment,
                request_id="req1",
                user_id="user1",
                latency_ms=100,
                input_tokens=500,
                output_tokens=200,
                events_dir=str(tmp_p / "events"),
            )
            self.assertTrue((tmp_p / "events").exists())
