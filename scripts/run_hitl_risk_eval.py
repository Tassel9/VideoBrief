"""Repeatable labelled baseline for the deterministic HITL risk policy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.hitl.risk_engine import RiskEngine
from mcp.tool_manifest import ToolManifest


def evaluate(dataset_path: Path, policy_path: Path) -> dict:
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    engine = RiskEngine(str(policy_path), mode="shadow")
    rows = []
    correct = 0
    for case in dataset["cases"]:
        evaluation = engine.evaluate(
            ToolManifest(**case["manifest"]),
            case.get("params", {}),
            case.get("context", {}),
        )
        actual = evaluation.snapshot.action.value
        matched = actual == case["expected_action"]
        correct += int(matched)
        rows.append({
            "id": case["id"],
            "expected": case["expected_action"],
            "actual": actual,
            "score": evaluation.snapshot.score,
            "matched": matched,
        })
    total = len(rows)
    return {
        "dataset_version": dataset["dataset_version"],
        "policy_version": engine.policy_version,
        "policy_hash": engine.policy_hash,
        "total": total,
        "correct": correct,
        "accuracy": correct / total if total else 0,
        "passed": correct == total,
        "cases": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=Path("config/eval/hitl_risk_cases.json"))
    parser.add_argument("--policy", type=Path, default=Path("config/hitl_risk_policy.yaml"))
    parser.add_argument("--output", type=Path, default=Path("reports/hitl_risk_baseline.json"))
    args = parser.parse_args()
    report = evaluate(args.dataset, args.policy)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("total", "correct", "accuracy", "passed")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
