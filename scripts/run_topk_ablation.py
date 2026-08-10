from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.topk_ablation import build_topk_ablation, load_topk_run, write_topk_ablation


def main() -> int:
    parser = argparse.ArgumentParser(description="Run final-context Top-K ablation against one frozen case set")
    parser.add_argument("--cases", required=True)
    parser.add_argument("--data-root", default="")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--ks", default="3,5,10,20")
    parser.add_argument("--candidate-k", type=int, default=0, help="Use one fixed candidate pool; 0 uses policy multiplier")
    parser.add_argument("--profile", choices=("pr", "nightly", "release"), default="nightly")
    parser.add_argument("--run-prefix", default="")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--semantic-judge", action="store_true")
    parser.add_argument("--ragas", action="store_true")
    args = parser.parse_args()

    ks = sorted({int(value.strip()) for value in args.ks.split(",") if value.strip()})
    if len(ks) < 2 or any(value < 1 or value > 50 for value in ks):
        raise SystemExit("--ks must contain at least two distinct values between 1 and 50")
    if args.candidate_k and args.candidate_k < max(ks):
        raise SystemExit("--candidate-k must be 0 or at least the largest final K")
    prefix = args.run_prefix or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reports = []
    for top_k in ks:
        run_id = f"{prefix}-topk-{top_k}"
        command = [
            sys.executable,
            str(ROOT / "scripts" / "run_document_benchmark.py"),
            "--cases", args.cases,
            "--profile", args.profile,
            "--mode", "service",
            "--base-url", args.base_url,
            "--run-id", run_id,
            "--timeout", str(args.timeout),
            "--top-k", str(top_k),
        ]
        if args.data_root:
            command.extend(["--data-root", args.data_root])
        if args.candidate_k:
            command.extend(["--candidate-k", str(args.candidate_k)])
        if args.semantic_judge:
            command.append("--semantic-judge")
        if args.ragas:
            command.append("--ragas")
        completed = subprocess.run(command, cwd=ROOT, env=os.environ.copy(), check=False)
        report_dir = ROOT / "reports" / "document_benchmark" / run_id
        if completed.returncode not in (0, 2) or not (report_dir / "summary.json").exists():
            raise SystemExit(f"Top-K run {top_k} failed with exit code {completed.returncode}")
        reports.append(load_topk_run(top_k, report_dir))

    payload = build_topk_ablation(reports)
    output = ROOT / "reports" / "document_benchmark" / f"{prefix}-topk-ablation"
    write_topk_ablation(payload, output)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
