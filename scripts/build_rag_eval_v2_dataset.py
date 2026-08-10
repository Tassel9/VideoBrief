#!/usr/bin/env python3
"""Freeze rag-eval-v2 splits from reviewed, sanitized real-query records."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List


SPLIT_TARGETS = {"calibration": 80, "validation": 40, "holdout": 80}
ANSWERABILITY_VALUES = {"sufficient", "insufficient", "conflict", "unsupported_scope"}
FORBIDDEN_RAW_FIELDS = {"user_id", "email", "phone", "ip_address", "raw_request"}


def load_reviewed_queries(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen_queries = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        forbidden = FORBIDDEN_RAW_FIELDS.intersection(row)
        if forbidden:
            raise ValueError(f"{path}:{line_number} contains forbidden raw fields: {sorted(forbidden)}")
        required = (
            "id", "query", "type", "tenant_id", "modality", "answerability",
            "source", "sanitization_reviewed_by",
        )
        missing = [name for name in required if not str(row.get(name) or "").strip()]
        if missing:
            raise ValueError(f"{path}:{line_number} missing required fields: {missing}")
        if row["source"] != "sanitized_real_query":
            raise ValueError(f"{path}:{line_number} is not a sanitized real query")
        if row["answerability"] not in ANSWERABILITY_VALUES:
            raise ValueError(f"{path}:{line_number} has invalid answerability")
        if not (row.get("gold_doc_ids") or row.get("expected_doc_ids")) and row["answerability"] == "sufficient":
            raise ValueError(f"{path}:{line_number} sufficient case has no gold document")
        normalized_query = " ".join(str(row["query"]).lower().split())
        if normalized_query in seen_queries:
            raise ValueError(f"{path}:{line_number} duplicates a query")
        seen_queries.add(normalized_query)
        rows.append(dict(row))
    return rows


def stratified_split(rows: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    records = list(rows)
    required_count = sum(SPLIT_TARGETS.values())
    if len(records) != required_count:
        raise ValueError(f"rag-eval-v2 requires exactly {required_count} reviewed queries")
    tenants = {str(row["tenant_id"]) for row in records}
    if len(tenants) < 3:
        raise ValueError("rag-eval-v2 requires at least three tenant aliases")
    states = {str(row["answerability"]) for row in records}
    if not {"sufficient", "insufficient", "conflict"}.issubset(states):
        raise ValueError("dataset must contain sufficient, insufficient, and conflict cases")

    groups: Dict[tuple[str, ...], List[Dict[str, Any]]] = defaultdict(list)
    for row in records:
        key = (
            str(row["tenant_id"]), str(row["type"]), str(row["modality"]),
            str(row["answerability"]),
        )
        groups[key].append(row)
    ordered: List[Dict[str, Any]] = []
    while groups:
        for key in sorted(list(groups)):
            bucket = groups[key]
            bucket.sort(key=lambda row: _stable_hash(str(row["id"])))
            ordered.append(bucket.pop(0))
            if not bucket:
                del groups[key]

    splits = {name: [] for name in SPLIT_TARGETS}
    schedule = ("calibration", "holdout", "validation", "calibration", "holdout")
    for index, row in enumerate(ordered):
        preferred = schedule[index % len(schedule)]
        if len(splits[preferred]) >= SPLIT_TARGETS[preferred]:
            preferred = next(
                name for name, target in SPLIT_TARGETS.items() if len(splits[name]) < target
            )
        item = dict(row)
        item["split"] = preferred
        splits[preferred].append(item)
    if {name: len(items) for name, items in splits.items()} != SPLIT_TARGETS:
        raise AssertionError("split allocation invariant failed")
    return splits


def write_frozen_splits(splits: Dict[str, List[Dict[str, Any]]], destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    manifest: Dict[str, Any] = {
        "evaluation_contract": "rag-eval-v2",
        "source": "sanitized_real_query",
        "splits": {},
    }
    for name, rows in splits.items():
        payload = {
            "evaluation_contract": "rag-eval-v2",
            "split": name,
            "case_count": len(rows),
            "cases": rows,
        }
        path = destination / f"{name}.json"
        content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        path.write_text(content, encoding="utf-8")
        manifest["splits"][name] = {
            "path": path.name,
            "case_count": len(rows),
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        }
    manifest_path = destination / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def _stable_hash(value: str) -> str:
    return hashlib.sha256(("rag-eval-v2:" + value).encode("utf-8")).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Reviewed sanitized real-query JSONL")
    parser.add_argument("--output-dir", default="evaluation/rag_eval_v2")
    args = parser.parse_args()
    rows = load_reviewed_queries(Path(args.input))
    manifest = write_frozen_splits(stratified_split(rows), Path(args.output_dir))
    print(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
