#!/usr/bin/env python3
"""Record a fail-closed Shadow/Canary transition in the release ledger."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.release_ledger import update_canary_status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument(
        "--stage",
        required=True,
        choices=("shadow", "canary_5", "canary_25", "canary_100", "promoted", "rolled_back"),
    )
    parser.add_argument("--shadow-days", type=float, default=0)
    parser.add_argument("--query-count", type=int, default=0)
    parser.add_argument("--scope-leaks", type=int, default=0)
    parser.add_argument("--error-rate-delta", type=float, default=0)
    parser.add_argument("--p95-delta", type=float, default=0)
    parser.add_argument("--cost-delta", type=float, default=0)
    parser.add_argument("--answer-delta", type=float, default=0)
    parser.add_argument("--faithfulness-delta", type=float, default=0)
    parser.add_argument("--note", default="")
    args = parser.parse_args()
    event = update_canary_status(**vars(args))
    print(json.dumps(event, ensure_ascii=False, indent=2))
    return 2 if event["stage"] == "rolled_back" else 0


if __name__ == "__main__":
    raise SystemExit(main())
