"""Run a Harness Eval plan against isolated baseline and candidate trees."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.harness.gate import GateEngine
from evaluation.harness.impact import ImpactAnalyzer
from evaluation.harness.models import ChangeSet, GateDecision
from evaluation.harness.registry import EvalRegistry
from evaluation.harness.runner import CommandEvalRunner


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline-root", type=Path, required=True)
    parser.add_argument("--candidate-root", type=Path, required=True)
    parser.add_argument("--file", action="append", required=True)
    parser.add_argument("--integrity-verified", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    registry = EvalRegistry.load(root / "config/harness/evals.yaml")
    plan = ImpactAnalyzer.load(registry, root / "config/harness/impact_rules.yaml").analyze(
        ChangeSet.from_files(args.file)
    )
    baseline, candidate = CommandEvalRunner(registry).run_pair(
        plan, baseline_root=args.baseline_root, candidate_root=args.candidate_root
    )
    report = GateEngine(registry).evaluate(
        plan,
        baseline=baseline,
        candidate=candidate,
        integrity_verified=args.integrity_verified,
    )
    rendered = json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
    args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report.decision in {GateDecision.PASS, GateDecision.WARN} else 1


if __name__ == "__main__":
    raise SystemExit(main())
