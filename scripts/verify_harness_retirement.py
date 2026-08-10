"""Exit non-zero if retired runtime assets remain in the candidate tree."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.harness.retirement import verify_retirement


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    violations = verify_retirement(args.root.resolve())
    if violations:
        for violation in violations:
            print(f"BLOCK {violation.kind} {violation.path}: {violation.detail}")
        return 1
    print("PASS: retired Agent runtime paths, symbols and flags are absent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
