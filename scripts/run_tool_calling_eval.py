#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from evaluation.tool_calling.tool_eval_runner import (  # noqa: E402
    OracleSmokeAgentRunner,
    ToolCallingEvalRunner,
    runner_from_trace_file,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run trace-first Tool Calling evaluation")
    parser.add_argument(
        "--dataset",
        default="evaluation/tool_calling/datasets/tool_calling_v1.jsonl",
    )
    parser.add_argument(
        "--registry",
        default="config/evaluation/tool_registry_snapshot.json",
    )
    parser.add_argument(
        "--gates",
        default="config/evaluation/tool_calling_gates.json",
    )
    parser.add_argument(
        "--lock",
        default="config/evaluation/tool_calling.lock.json",
    )
    parser.add_argument(
        "--output-dir",
        default="reports/tool_calling_eval",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--trace-input",
        help="JSONL containing one UnifiedTrace per case",
    )
    mode.add_argument(
        "--oracle-smoke",
        action="store_true",
        help="Run reference-plan smoke; never counts as model evidence",
    )
    parser.add_argument("--model", default="")
    parser.add_argument("--prompt-version", default="")
    parser.add_argument("--prompt-sha256", default="")
    parser.add_argument("--runtime-version", default="")
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    agent_runner = (
        runner_from_trace_file(args.trace_input)
        if args.trace_input
        else OracleSmokeAgentRunner()
    )
    runner = ToolCallingEvalRunner(
        dataset_path=args.dataset,
        registry_path=args.registry,
        gates_path=args.gates,
        lock_path=args.lock,
        agent_runner=agent_runner,
        model=args.model,
        prompt_version=args.prompt_version,
        prompt_sha256=args.prompt_sha256,
        runtime_version=args.runtime_version,
    )
    report = await runner.run()
    json_path, markdown_path = runner.write_report(report, args.output_dir)
    print(json.dumps({
        "gate": report["gate"]["decision"],
        "cases": report["coverage"]["cases"],
        "json": str(json_path),
        "markdown": str(markdown_path),
    }, ensure_ascii=False, indent=2))
    if report["gate"]["decision"] == "PASS":
        return 0
    if report["gate"]["decision"] == "INSUFFICIENT_EVIDENCE":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
