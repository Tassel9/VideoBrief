#!/usr/bin/env python3
# scripts/run_prompt_eval.py — Prompt 离线评测 CLI
"""Phase 1: 运行 prompt 版本离线评测的命令行入口。

用法:
    python scripts/run_prompt_eval.py --agent critic --prompt-version 1.1.0
    python scripts/run_prompt_eval.py --agent general --prompt-version 1.0.1 --compare 1.0.0
    python scripts/run_prompt_eval.py --all --dry-run
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

# 确保项目根目录在 sys.path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from evaluation.prompt_eval_runner import PromptEvalRunner
from agents.prompt_registry import PromptRegistry

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="DocFlow Prompt 离线评测")
    parser.add_argument("--agent", help="Agent 名称 (critic/general/supervisor/...)")
    parser.add_argument("--prompt-version", dest="prompt_version", help="Prompt 版本号")
    parser.add_argument("--compare", dest="compare_version", help="对比的 baseline 版本")
    parser.add_argument("--all", action="store_true", help="评测所有 agent 的 latest 版本")
    parser.add_argument("--dry-run", action="store_true", help="仅模拟运行，不写报告")
    parser.add_argument("--prompts-dir", default="config/prompts", help="Prompt YAML 目录")
    parser.add_argument("--reports-dir", default="reports/prompt_eval", help="报告输出目录")

    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    runner = PromptEvalRunner(
        prompts_dir=args.prompts_dir,
        reports_dir=args.reports_dir,
        dry_run=args.dry_run,
    )

    if args.all:
        registry = PromptRegistry(prompts_dir=args.prompts_dir, strict=False)
        agents = registry.list_agents()
        for agent in agents:
            try:
                report = runner.run(agent, "latest")
                print(f"[{agent}] v{report.prompt_version} OK sha256={report.prompt_sha256[:8]}")
            except Exception as ex:
                logger.error("[%s] 评测失败: %s", agent, ex)
        return

    if not args.agent or not args.prompt_version:
        parser.error("必须提供 --agent 和 --prompt-version，或使用 --all")

    report = runner.run(
        args.agent,
        args.prompt_version,
        compare_version=args.compare_version,
    )

    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
