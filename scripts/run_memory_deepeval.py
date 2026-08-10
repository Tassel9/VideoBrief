#!/usr/bin/env python3
"""Run optional DeepEval KnowledgeRetentionMetric on exported conversations."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.memory_deepeval_adapter import load_conversations, run_knowledge_retention


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--model", default="")
    args = parser.parse_args()
    rows = load_conversations(args.dataset)
    run_knowledge_retention(
        rows,
        threshold=args.threshold,
        model=args.model or None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

