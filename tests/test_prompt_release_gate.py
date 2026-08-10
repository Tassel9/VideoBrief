# tests/test_prompt_release_gate.py — 发布门禁单元测试
"""Phase 2: 发布门禁规则测试（schema、报告一致性、阈值）。"""
from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.validate_prompt_release import validate_prompt_release
from evaluation.prompt_eval_models import ReleaseGateResult


def _dedent(text: str) -> str:
    return textwrap.dedent(text).strip() + "\n"


class TestReleaseGate(unittest.TestCase):
    """发布门禁测试。"""

    def test_legacy_version_rejected(self):
        """旧 v1.0 格式版本不允许发布。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            prompts_dir = tmp_p / "prompts"
            prompts_dir.mkdir()
            (prompts_dir / "critic.yaml").write_text(_dedent("""\
                versions:
                  - version: "v1.0"
                    date: "2026-06-25"
                    changelog: "test"
                    template: "T"
            """), encoding="utf-8")
            result = validate_prompt_release(
                "critic", "v1.0",
                prompts_dir=str(prompts_dir),
                reports_dir=str(tmp_p / "reports" / "prompt_eval"),
                offline=True,
            )
            self.assertFalse(result.passed)
            self.assertTrue(any("旧格式" in e for e in result.errors))

    def test_valid_semver_passes_enum_checks(self):
        """semver 版本 + 完整元数据 → 枚举和 schema 校验通过，sha256 不匹配时有 error。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # 先创建 eval report
            eval_dir = tmp_p / "reports" / "prompt_eval"
            eval_dir.mkdir(parents=True)
            report_path = eval_dir / "critic_1.1.0.json"
            report_path.write_text('{"agent":"critic","prompt_version":"1.1.0",'
                                   '"prompt_sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",'
                                   '"metrics":{"regression_pass_rate":0.97}}',
                                   encoding="utf-8")
            # 用 as_posix() 避免 Windows 反斜杠导致 YAML 解析错误
            rp = report_path.as_posix()
            # 再写 YAML，引用已存在的 report
            prompts_dir = tmp_p / "prompts"
            prompts_dir.mkdir()
            (prompts_dir / "critic.yaml").write_text(_dedent(f"""\
                versions:
                  - version: "1.1.0"
                    change_type: "minor"
                    date: "2026-06-25"
                    owner: "docflow"
                    reason: "增强审查"
                    changelog: "test"
                    compatibility: "backward_compatible"
                    risk_level: "medium"
                    eval_report: "{rp}"
                    template: "T"
            """), encoding="utf-8")
            result = validate_prompt_release(
                "critic", "1.1.0",
                prompts_dir=str(prompts_dir),
                reports_dir=str(eval_dir),
                offline=True,
            )
            # sha256 不匹配（template "T" 的 sha256 ≠ eval report 中记录的值）
            self.assertFalse(result.passed)

    def test_invalid_change_type_fails(self):
        """非法 change_type 导致门禁失败。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            prompts_dir = tmp_p / "prompts"
            prompts_dir.mkdir()
            (prompts_dir / "critic.yaml").write_text(_dedent("""\
                versions:
                  - version: "1.1.0"
                    change_type: "invalid"
                    date: "2026-06-25"
                    owner: "docflow"
                    reason: "test"
                    changelog: "test"
                    compatibility: "backward_compatible"
                    risk_level: "low"
                    eval_report: "reports/prompt_eval/critic_1.1.0.json"
                    template: "T"
            """), encoding="utf-8")
            result = validate_prompt_release(
                "critic", "1.1.0",
                prompts_dir=str(prompts_dir),
                reports_dir=str(tmp_p / "reports" / "prompt_eval"),
                offline=True,
            )
            self.assertFalse(result.passed)

    def test_high_risk_requires_manual_approval(self):
        """high risk 版本要求人工确认。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            prompts_dir = tmp_p / "prompts"
            prompts_dir.mkdir()
            eval_dir = tmp_p / "reports" / "prompt_eval"
            eval_dir.mkdir(parents=True)
            report_path = eval_dir / "critic_1.1.0.json"
            report_path.write_text('{"agent":"critic","prompt_version":"1.1.0",'
                                   '"prompt_sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}',
                                   encoding="utf-8")
            rp = report_path.as_posix()
            (prompts_dir / "critic.yaml").write_text(_dedent(f"""\
                versions:
                  - version: "1.1.0"
                    change_type: "major"
                    date: "2026-06-25"
                    owner: "docflow"
                    reason: "破坏性变更"
                    changelog: "test"
                    compatibility: "breaking"
                    risk_level: "high"
                    eval_report: "{rp}"
                    template: "T"
            """), encoding="utf-8")
            result = validate_prompt_release(
                "critic", "1.1.0",
                prompts_dir=str(prompts_dir),
                reports_dir=str(eval_dir),
                offline=True,
            )
            self.assertTrue(result.requires_manual_approval)

    def test_missing_git_sha_fails(self):
        """缺少 git_sha 导致门禁失败。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            prompts_dir = tmp_p / "prompts"
            prompts_dir.mkdir()
            eval_dir = tmp_p / "reports" / "prompt_eval"
            eval_dir.mkdir(parents=True)
            report_path = eval_dir / "critic_1.1.0.json"
            report_path.write_text('{"agent":"critic","prompt_version":"1.1.0",'
                                   '"prompt_sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}',
                                   encoding="utf-8")
            rp = report_path.as_posix()
            (prompts_dir / "critic.yaml").write_text(_dedent(f"""\
                versions:
                  - version: "1.1.0"
                    change_type: "patch"
                    date: "2026-06-25"
                    owner: "docflow"
                    reason: "test"
                    changelog: "test"
                    compatibility: "backward_compatible"
                    risk_level: "low"
                    eval_report: "{rp}"
                    template: "T"
            """), encoding="utf-8")
            env = {"DOCFLOW_GIT_SHA": "", "GIT_SHA": "", "COMMIT_SHA": ""}
            with patch.dict(os.environ, env, clear=False):
                for key in ("DOCFLOW_GIT_SHA", "GIT_SHA", "COMMIT_SHA"):
                    os.environ.pop(key, None)
                result = validate_prompt_release(
                    "critic", "1.1.0",
                    prompts_dir=str(prompts_dir),
                    reports_dir=str(eval_dir),
                    offline=True,
                )
            self.assertFalse(result.passed)
            self.assertTrue(any("git_sha" in e.lower() for e in result.errors))

    def test_release_gate_result_structure(self):
        """门禁结果结构完整性。"""
        result = ReleaseGateResult(
            agent="critic",
            prompt_version="1.1.0",
            passed=True,
            checks=[{"name": "semver", "passed": True}],
        )
        d = result.to_dict()
        self.assertIn("agent", d)
        self.assertIn("passed", d)
        self.assertIn("checks", d)
        self.assertIn("errors", d)
        self.assertIn("warnings", d)
        self.assertIn("requires_manual_approval", d)
