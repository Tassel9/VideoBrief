#!/usr/bin/env python3
# scripts/validate_prompt_release.py — Prompt 发布门禁
"""Phase 2: 发布前校验 prompt schema、报告、hash 和门禁阈值。

用法:
    python scripts/validate_prompt_release.py --agent critic --prompt-version 1.1.0
    python scripts/validate_prompt_release.py --all
    python scripts/validate_prompt_release.py --all --offline
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from agents.prompt_registry import (
    PromptRegistry,
    _compute_prompt_sha256,
    _is_legacy_version,
)
from evaluation.prompt_eval_models import ReleaseGateResult

logger = logging.getLogger(__name__)

# 默认门禁阈值
DEFAULT_THRESHOLDS = {
    "regression_pass_rate_min": 0.95,
    "latency_increase_max_pct": 0.10,
    "token_cost_increase_max_pct": 0.15,
    "quality_decline_max": 0.0,  # 不允许质量下降
    "quality_improvement_claimed_min": 0.02,  # 声明提升至少 +2%
}


def _load_eval_report(report_path: str) -> Optional[Dict[str, Any]]:
    """加载评测报告 JSON。"""
    p = Path(report_path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as ex:
        logger.warning("无法加载评测报告 %s: %s", report_path, ex)
        return None


def validate_prompt_release(
    agent: str,
    prompt_version: str,
    *,
    prompts_dir: str = "config/prompts",
    reports_dir: str = "reports/prompt_eval",
    offline: bool = False,
    thresholds: Optional[Dict[str, float]] = None,
) -> ReleaseGateResult:
    """执行发布门禁校验，返回门禁结果。"""
    th = thresholds or DEFAULT_THRESHOLDS
    registry = PromptRegistry(prompts_dir=prompts_dir, strict=False)
    selection = registry.resolve(agent, prompt_version)

    checks: List[Dict[str, Any]] = []
    errors: List[str] = []
    warnings: List[str] = []
    requires_manual = False

    # 1. semver 校验
    if _is_legacy_version(selection.version):
        errors.append(f"版本号 {selection.version} 为旧格式，不允许发布")
    else:
        checks.append({"name": "semver", "passed": True, "detail": selection.version})

    # 2. YAML schema 完整
    missing = []
    for field in ("change_type", "reason", "risk_level", "eval_report"):
        if not getattr(selection, field, "").strip():
            missing.append(field)
    if missing:
        errors.append(f"缺少必填元数据: {', '.join(missing)}")
    else:
        checks.append({"name": "schema_complete", "passed": True})

    # 3. change_type / compatibility / risk_level 枚举
    enum_ok = True
    if selection.change_type not in ("patch", "minor", "major"):
        errors.append(f"change_type='{selection.change_type}' 无效")
        enum_ok = False
    if selection.compatibility not in ("backward_compatible", "breaking", "unknown"):
        errors.append(f"compatibility='{selection.compatibility}' 无效")
        enum_ok = False
    if selection.risk_level not in ("low", "medium", "high"):
        errors.append(f"risk_level='{selection.risk_level}' 无效")
        enum_ok = False
    if enum_ok:
        checks.append({"name": "enum_valid", "passed": True})

    # 4. git_sha
    if not selection.git_sha:
        errors.append("缺少 git_sha")
    else:
        checks.append({"name": "git_sha", "passed": True})

    # 5. eval_report 存在且内容一致
    if selection.eval_report:
        eval_data = _load_eval_report(selection.eval_report)
        if eval_data is None:
            if selection.risk_level == "high":
                errors.append(f"eval_report 不存在: {selection.eval_report}")
            else:
                warnings.append(f"eval_report 不存在: {selection.eval_report}（非 high risk，仅告警）")
        else:
            # 校验 eval report 中的字段一致性
            if eval_data.get("prompt_version") != selection.version:
                errors.append(
                    f"eval_report.prompt_version={eval_data.get('prompt_version')} "
                    f"!= YAML version={selection.version}"
                )
            if eval_data.get("prompt_sha256") != selection.prompt_sha256:
                errors.append(
                    f"eval_report.prompt_sha256 与当前模板不一致"
                )
            checks.append({"name": "eval_report_exists", "passed": True})

            # 6. 指标阈值（非 offline 模式）
            if not offline and eval_data.get("metrics"):
                m = eval_data["metrics"]
                # 回归通过率
                reg = m.get("regression_pass_rate", 0)
                if reg < th.get("regression_pass_rate_min", 0.95):
                    errors.append(f"回归通过率 {reg:.2f} < {th['regression_pass_rate_min']}")
                else:
                    checks.append({"name": "regression_pass_rate", "passed": True, "value": reg})

                # 比较指标
                comp = eval_data.get("comparison") or {}
                latency_delta = comp.get("avg_latency_delta_pct", 0)
                if latency_delta > th.get("latency_increase_max_pct", 0.10):
                    warnings.append(f"延迟增加 {latency_delta:.1%} > {th['latency_increase_max_pct']:.0%}")
                tokens_delta = comp.get("avg_tokens_delta_pct", 0)
                if tokens_delta > th.get("token_cost_increase_max_pct", 0.15):
                    warnings.append(f"token 成本增加 {tokens_delta:.1%} > {th['token_cost_increase_max_pct']:.0%}")
                checks.append({"name": "latency_threshold", "passed": latency_delta <= th.get("latency_increase_max_pct", 0.10)})
                checks.append({"name": "token_cost_threshold", "passed": tokens_delta <= th.get("token_cost_increase_max_pct", 0.15)})
    else:
        warnings.append("未配置 eval_report，跳过报告一致性校验")

    # 7. high risk / breaking 人工确认
    if selection.risk_level == "high" or selection.compatibility == "breaking":
        requires_manual = True
        warnings.append(f"risk_level={selection.risk_level}, compatibility={selection.compatibility}，需要人工确认")

    passed = len(errors) == 0

    return ReleaseGateResult(
        agent=agent,
        prompt_version=prompt_version,
        passed=passed,
        checks=checks,
        errors=errors,
        warnings=warnings,
        requires_manual_approval=requires_manual,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="DocFlow Prompt 发布门禁")
    parser.add_argument("--agent", help="Agent 名称")
    parser.add_argument("--prompt-version", dest="prompt_version", help="Prompt 版本号")
    parser.add_argument("--all", action="store_true", help="校验所有 agent 的 latest 版本")
    parser.add_argument("--offline", action="store_true", help="离线模式：只校验 schema，不校验真实指标")
    parser.add_argument("--prompts-dir", default="config/prompts")
    parser.add_argument("--reports-dir", default="reports/prompt_eval")

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    if args.all:
        registry = PromptRegistry(prompts_dir=args.prompts_dir, strict=False)
        all_passed = True
        for agent in registry.list_agents():
            if agent in ("code",):
                continue
            result = validate_prompt_release(
                agent, "latest",
                prompts_dir=args.prompts_dir,
                reports_dir=args.reports_dir,
                offline=args.offline,
            )
            status = "PASS" if result.passed else "FAIL"
            if result.requires_manual_approval:
                status += " (需要人工确认)"
            print(f"[{agent}] {status}")
            if result.errors:
                for e in result.errors:
                    print(f"  ERROR: {e}")
            if result.warnings:
                for w in result.warnings:
                    print(f"  WARN: {w}")
            if not result.passed:
                all_passed = False
        sys.exit(0 if all_passed else 1)
        return

    if not args.agent or not args.prompt_version:
        parser.error("必须提供 --agent 和 --prompt-version，或使用 --all")

    result = validate_prompt_release(
        args.agent, args.prompt_version,
        prompts_dir=args.prompts_dir,
        reports_dir=args.reports_dir,
        offline=args.offline,
    )

    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    sys.exit(0 if result.passed else 1)


if __name__ == "__main__":
    main()
