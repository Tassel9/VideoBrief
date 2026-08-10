#!/usr/bin/env python3
# scripts/analyze_prompt_experiment.py — 实验分析 CLI
"""Phase 4: 分析实验事件 JSONL，输出统计结论和晋升/回滚建议。

用法:
    python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625
    python scripts/analyze_prompt_experiment.py --experiment critic_prompt_ab_20260625 --format markdown
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from evaluation.prompt_experiment_stats import analyze_experiment


def main() -> None:
    parser = argparse.ArgumentParser(description="DocFlow Prompt 实验分析")
    parser.add_argument("--experiment", required=True, help="实验 ID")
    parser.add_argument("--events", default="data/prompt_experiments", help="实验事件目录")
    parser.add_argument("--format", choices=["json", "markdown"], default="json")
    parser.add_argument("--min-samples", dest="min_samples", type=int, default=1000,
                        help="每 variant 最小样本量")

    args = parser.parse_args()

    # 找到最新的事件文件
    events_dir = Path(args.events)
    jsonl_files = sorted(events_dir.glob("events_*.jsonl"), reverse=True)
    events_path = str(jsonl_files[0]) if jsonl_files else str(events_dir / "events_unknown.jsonl")

    analysis = analyze_experiment(
        args.experiment,
        events_path,
        min_samples_per_variant=args.min_samples,
    )

    if args.format == "markdown":
        print(f"# 实验分析: {analysis.experiment_id}")
        print(f"状态: {analysis.status}")
        print(f"样本量: control={analysis.samples['control']}, treatment={analysis.samples['treatment']}")
        print(f"建议: {analysis.recommendation}")
        if analysis.primary_metric:
            pm = analysis.primary_metric
            print(f"\n## 主指标: {pm.name}")
            print(f"- control: {pm.control:.4f}")
            print(f"- treatment: {pm.treatment:.4f}")
            print(f"- delta: {pm.delta:.4f}")
            print(f"- p-value: {pm.p_value:.4f}")
            print(f"- 95% CI: [{pm.confidence_interval[0]:.4f}, {pm.confidence_interval[1]:.4f}]")
            print(f"- 显著: {'是' if pm.significant else '否'}")
        if analysis.guardrails:
            print(f"\n## Guardrail 指标")
            for g in analysis.guardrails:
                print(f"- {g.name}: control={g.control:.2f}, treatment={g.treatment:.2f}, "
                      f"p={g.p_value:.4f}, worse={'是' if g.worse else '否'}")
    else:
        print(json.dumps(analysis.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
