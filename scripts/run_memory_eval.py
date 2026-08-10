#!/usr/bin/env python3
"""Run VideoBrief's deterministic memory lifecycle evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.memory_evaluator import MemoryEvaluator, dataset_sha256, load_gates
from evaluation.memory_lifecycle_runner import load_lifecycle_cases, run_dataset


DEFAULT_DATASET = ROOT / "evaluation/memory_eval_v1/lifecycle_cases.json"
DEFAULT_GATES = ROOT / "config/evaluation/memory_eval_gates.json"
DEFAULT_LOCK = ROOT / "config/evaluation/memory_lifecycle.lock.json"


def _load_external_benchmark(path: str) -> Dict[str, Any]:
    if not path:
        return {}
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    metric_names = {"recall_at_5", "mrr", "mrr_at_5", "precision_at_5", "answer_accuracy"}
    variants: Dict[str, Dict[str, float]] = {}
    for variant, row in metrics.items():
        if isinstance(row, dict):
            variants[str(variant)] = {
                key: float(value)
                for key, value in row.items()
                if key in metric_names and isinstance(value, (int, float))
            }
    if not variants:
        variants["default"] = {
            key: float(value)
            for key, value in metrics.items()
            if key in metric_names and isinstance(value, (int, float))
        }
    return {
        "longmemeval": {
            "schema_version": payload.get("schema_version", ""),
            "status": payload.get("status", ""),
            "diagnostic_only": bool(payload.get("diagnostic_only", False)),
            "question_count": int(payload.get("evaluated_question_count", 0) or 0),
            "metrics_by_variant": variants,
            "report_path": source.resolve().as_posix(),
        }
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--gates", default=str(DEFAULT_GATES))
    parser.add_argument("--lock", default=str(DEFAULT_LOCK))
    parser.add_argument("--output", required=True)
    parser.add_argument("--version", default="memory-lifecycle-v1")
    parser.add_argument("--longmemeval-report", default="")
    parser.add_argument(
        "--enforce",
        action="store_true",
        help="return exit code 2 when a required lifecycle gate fails",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset_path = Path(args.dataset)
    cases = load_lifecycle_cases(dataset_path)
    digest = dataset_sha256(dataset_path)
    lock = json.loads(Path(args.lock).read_text(encoding="utf-8"))
    if digest != str(lock.get("sha256") or ""):
        raise ValueError("memory lifecycle dataset SHA-256 does not match its lock")
    if len(cases) != int(lock.get("case_count") or 0):
        raise ValueError("memory lifecycle case count does not match its lock")
    observations = run_dataset(dataset_path)
    report = MemoryEvaluator(load_gates(args.gates)).evaluate(
        observations,
        version=args.version,
        dataset_hash=digest,
        external_benchmarks=_load_external_benchmark(args.longmemeval_report),
        trace={
            "runner": "VideoBrief deterministic component runner",
            "dataset_path": dataset_path.resolve().as_posix(),
            "source_case_count": len(cases),
            "public_semantic_benchmark": "scripts/run_longmemeval_evo_eval.py",
        },
    )
    MemoryEvaluator.save(report, args.output)
    print(json.dumps({
        "status": report.status,
        "case_count": report.case_count,
        "metrics": report.metrics,
        "failed_gates": list(report.failures),
        "output": Path(args.output).resolve().as_posix(),
    }, ensure_ascii=False, sort_keys=True))
    return 2 if args.enforce and report.status != "passed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
