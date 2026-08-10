#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from evaluation.evo_parameter_selection import load_reports, select_parameters


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("reports", nargs="+")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    paths = [Path(value) for value in args.reports]
    reports, hashes = load_reports(paths)
    selection = select_parameters(reports)
    selection["input_report_sha256"] = hashes
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(selection, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(selection, sort_keys=True))
    return 0 if selection["status"] != "blocked" else 2


if __name__ == "__main__":
    raise SystemExit(main())

