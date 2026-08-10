"""Build a deterministic Harness Eval plan from Git diff or explicit files."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.harness.impact import ImpactAnalyzer
from evaluation.harness.models import ChangeSet
from evaluation.harness.registry import EvalRegistry


def _git_files(root: Path, base: str, head: str) -> list[str]:
    completed = subprocess.run(
        ["git", "diff", "--name-only", base, head],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base", default="HEAD~1")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--file", action="append", default=[])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    files = args.file or _git_files(root, args.base, args.head)
    changes = ChangeSet.from_files(
        files, base_ref=args.base, head_ref=args.head, source="explicit" if args.file else "git"
    )
    registry = EvalRegistry.load(root / "config/harness/evals.yaml")
    plan = ImpactAnalyzer.load(registry, root / "config/harness/impact_rules.yaml").analyze(changes)
    rendered = json.dumps(plan.to_dict(), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if plan.eval_ids else 2


if __name__ == "__main__":
    raise SystemExit(main())
