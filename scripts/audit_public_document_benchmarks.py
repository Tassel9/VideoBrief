from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.document_benchmark_models import file_sha256, load_cases
from evaluation.public_benchmark_manifest import load_public_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit public benchmark readiness without accepting licenses")
    parser.add_argument("--manifest", default="config/evaluation/public_document_benchmarks.json")
    parser.add_argument("--data-dir", default="data/evaluation/public")
    parser.add_argument("--lock-dir", default="config/evaluation/public_document_benchmark_locks")
    parser.add_argument("--output", default="reports/document_benchmark/public_dataset_readiness.json")
    args = parser.parse_args()

    manifest = load_public_manifest(ROOT / args.manifest)
    results = []
    for dataset in manifest["datasets"]:
        results.append(_audit_dataset(dataset, ROOT / args.data_dir, ROOT / args.lock_dir))
    payload = {
        "schema_version": "public-document-benchmark-readiness-v1",
        "ready_count": sum(item["status"] == "ready" for item in results),
        "blocked_count": sum(item["status"] != "ready" for item in results),
        "datasets": results,
    }
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ready_count"] else 2


def _audit_dataset(dataset: Dict[str, Any], data_root: Path, lock_root: Path) -> Dict[str, Any]:
    name = dataset["name"]
    version = dataset["version"]
    destination = data_root / name / version
    lock_path = lock_root / f"{name}-{version}.lock.json"
    cases_path = destination / "release_cases.jsonl"
    result = {
        "dataset": name,
        "version": version,
        "source": dataset["source"],
        "license": dataset["license"],
        "requires_acceptance": bool(dataset.get("requires_acceptance")),
        "status": "not_prepared",
        "reason": "dataset artifacts and lock are not present",
    }
    if not lock_path.is_file() or not cases_path.is_file():
        if dataset.get("requires_acceptance"):
            result["status"] = "blocked_requires_explicit_acceptance"
            result["reason"] = "run legal/terms review, acquire the artifact, then invoke the preparation script with --accept-license"
        return result
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        cases = load_cases(cases_path)
        if lock.get("dataset") != name or lock.get("version") != version:
            raise ValueError("lock dataset/version does not match public manifest")
        missing = [case.input_file for case in cases if not (destination / case.input_file).is_file()]
        if missing:
            raise ValueError(f"missing inputs: {missing[:5]}")
        if dataset.get("requires_acceptance") and not lock.get("accepted"):
            raise ValueError("required license acceptance is absent from lock")
        observed_hashes: Dict[str, str] = {}
        for case in cases:
            observed = observed_hashes.get(case.input_file)
            if observed is None:
                observed = file_sha256(destination / case.input_file)
                observed_hashes[case.input_file] = observed
            if observed != case.input_sha256:
                raise ValueError(f"case input SHA-256 mismatch: {case.input_file}")
        for filename, expected in (lock.get("downloaded_file_sha256") or {}).items():
            relative_path = (Path("files") / filename).as_posix()
            observed = observed_hashes.get(relative_path)
            if observed is None:
                input_path = destination / relative_path
                if not input_path.is_file():
                    raise ValueError(f"locked input is missing: {relative_path}")
                observed = file_sha256(input_path)
            if observed != expected:
                raise ValueError(f"lock SHA-256 mismatch: {relative_path}")
    except Exception as ex:
        result["status"] = "invalid"
        result["reason"] = str(ex)
        return result
    result.update({
        "status": "ready",
        "reason": "lock, schema and local input files verified",
        "case_count": len(cases),
        "lock_path": _display_path(lock_path),
        "cases_path": _display_path(cases_path),
        "accepted": bool(lock.get("accepted")),
        "acquisition_scope": lock.get("acquisition_scope", "registered artifact"),
    })
    return result


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


if __name__ == "__main__":
    raise SystemExit(main())
