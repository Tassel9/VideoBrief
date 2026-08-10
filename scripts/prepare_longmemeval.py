#!/usr/bin/env python3
"""Download and verify the pinned official LongMemEval cleaned dataset."""
from __future__ import annotations

import argparse
import hashlib
import json
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOCK = ROOT / "config/evaluation/longmemeval_cleaned.lock.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_rows(rows: Any, *, expected_count: int = 500) -> Tuple[int, int]:
    if not isinstance(rows, list) or len(rows) != expected_count:
        raise ValueError(f"LongMemEval must contain exactly {expected_count} questions")
    question_ids: List[str] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("LongMemEval rows must be objects")
        for field in (
            "question_id", "question_type", "question", "answer", "haystack_session_ids",
            "haystack_dates", "haystack_sessions", "answer_session_ids",
        ):
            if field not in row:
                raise ValueError(f"LongMemEval row is missing {field}")
        question_ids.append(str(row["question_id"]))
        lengths = (
            len(row["haystack_session_ids"]), len(row["haystack_dates"]), len(row["haystack_sessions"])
        )
        if len(set(lengths)) != 1:
            raise ValueError("LongMemEval history arrays are not aligned")
    if len(question_ids) != len(set(question_ids)):
        raise ValueError("LongMemEval question ids must be unique")
    retrieval_count = sum(1 for question_id in question_ids if not question_id.endswith("_abs"))
    return len(question_ids), retrieval_count


def prepare(*, filename: str, output_dir: Path, lock_path: Path = DEFAULT_LOCK) -> Dict[str, Any]:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    file_lock = (lock.get("files") or {}).get(filename)
    if not file_lock:
        raise ValueError(f"file is not present in LongMemEval lock: {filename}")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / filename
    expected_sha = str(file_lock["sha256"])
    if not target.exists() or target.stat().st_size != int(file_lock["size"]) or _sha256(target) != expected_sha:
        partial = target.with_suffix(target.suffix + ".part")
        url = (
            "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
            f"{lock['revision']}/{filename}"
        )
        request = urllib.request.Request(url, headers={"User-Agent": "DocFlow-Evaluation/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as output:
            while True:
                chunk = response.read(8 * 1024 * 1024)
                if not chunk:
                    break
                output.write(chunk)
        if partial.stat().st_size != int(file_lock["size"]) or _sha256(partial) != expected_sha:
            partial.unlink(missing_ok=True)
            raise RuntimeError("LongMemEval download does not match the pinned size/SHA-256")
        partial.replace(target)
    rows = json.loads(target.read_text(encoding="utf-8"))
    question_count, retrieval_count = validate_rows(
        rows, expected_count=int(lock["expected_question_count"])
    )
    if retrieval_count != int(lock["expected_retrieval_question_count"]):
        raise ValueError("LongMemEval abstention/evidence split does not match the lock")
    manifest = {
        "schema_version": "docflow-longmemeval-prepared-v1",
        "dataset_revision": lock["revision"],
        "filename": filename,
        "path": target.resolve().as_posix(),
        "sha256": expected_sha,
        "question_count": question_count,
        "retrieval_question_count": retrieval_count,
        "answer_question_count": question_count,
        "license": lock["license"],
    }
    manifest_path = output_dir / f"{filename}.manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--filename", choices=("longmemeval_s_cleaned.json", "longmemeval_oracle.json"),
        default="longmemeval_s_cleaned.json",
    )
    parser.add_argument("--output-dir", default="data/evaluation/longmemeval")
    parser.add_argument("--lock", default=str(DEFAULT_LOCK))
    args = parser.parse_args()
    manifest = prepare(
        filename=args.filename, output_dir=Path(args.output_dir), lock_path=Path(args.lock)
    )
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

