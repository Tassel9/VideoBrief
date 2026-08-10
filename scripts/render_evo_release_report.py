#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from evaluation.evo_release_reporting import render_markdown, select_candidate


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="config/evaluation/evo_release_metrics.json")
    parser.add_argument("--output", default="doc/analysis/EVO_RAG_MEMORY_RELEASE_REPORT.md")
    args = parser.parse_args()
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    selected, _ = select_candidate(payload)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_markdown(payload), encoding="utf-8")
    print(json.dumps({"output": output.as_posix(), "selected": selected}, ensure_ascii=False))
    return 0 if selected != "blocked" else 2


if __name__ == "__main__":
    raise SystemExit(main())

