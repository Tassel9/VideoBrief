from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.public_benchmark_manifest import (
    assert_public_eval_only,
    deterministic_sample_ids,
    load_public_manifest,
    require_license_acceptance,
    safe_extract_archive,
    verify_sha256,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Register a legally acquired public document benchmark and freeze smoke/release samples"
    )
    parser.add_argument("dataset")
    parser.add_argument("--artifact", required=True, help="Locally acquired archive or normalized JSONL")
    parser.add_argument("--assets-dir", default="", help="Document assets referenced by a normalized JSONL")
    parser.add_argument("--expected-sha256", default="")
    parser.add_argument("--accept-license", action="store_true")
    parser.add_argument("--output-dir", default="data/evaluation/public")
    parser.add_argument("--lock-dir", default="config/evaluation/public_document_benchmark_locks")
    parser.add_argument("--manifest", default="config/evaluation/public_document_benchmarks.json")
    args = parser.parse_args()

    manifest = load_public_manifest(ROOT / args.manifest)
    dataset = next((item for item in manifest["datasets"] if item["name"] == args.dataset), None)
    if dataset is None:
        raise SystemExit(f"unknown dataset: {args.dataset}")
    require_license_acceptance(dataset, args.accept_license)
    artifact = Path(args.artifact).resolve()
    digest = verify_sha256(artifact, args.expected_sha256)
    destination = (ROOT / args.output_dir / dataset["name"] / dataset["version"]).resolve()
    destination.mkdir(parents=True, exist_ok=True)

    if artifact.suffix.lower() in {".jsonl", ".json"}:
        normalized = destination / "cases.jsonl"
        shutil.copy2(artifact, normalized)
        if args.assets_dir:
            assets = Path(args.assets_dir).resolve()
            if not assets.is_dir():
                raise SystemExit(f"assets directory does not exist: {assets}")
            shutil.copytree(assets, destination / "files", dirs_exist_ok=True)
    else:
        raw = destination / "raw"
        safe_extract_archive(artifact, raw)
        normalized = raw / "cases.jsonl"
        if not normalized.exists():
            raise SystemExit(
                "archive registered safely but has no normalized cases.jsonl; run the dataset-specific converter first"
            )

    records = [json.loads(line) for line in normalized.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert_public_eval_only(records)
    missing_inputs = [
        str(record.get("input_file") or "")
        for record in records
        if not (destination / str(record.get("input_file") or "")).is_file()
    ]
    if missing_inputs:
        raise SystemExit(f"normalized public cases reference missing input files: {missing_inputs[:5]}")
    sample_ids = [str(item.get("case_id") or item.get("id") or "") for item in records]
    seed = int(manifest["seed"])
    smoke = deterministic_sample_ids(sample_ids, int(manifest["smoke_size"]), seed)
    release = deterministic_sample_ids(sample_ids, int(manifest["release_size"]), seed)
    by_id = {str(item.get("case_id") or item.get("id") or ""): item for item in records}
    _write_jsonl(destination / "smoke_cases.jsonl", [by_id[case_id] for case_id in smoke])
    _write_jsonl(destination / "release_cases.jsonl", [by_id[case_id] for case_id in release])
    lock = {
        "dataset": dataset["name"],
        "version": dataset["version"],
        "source": dataset["source"],
        "license": dataset["license"],
        "accepted": bool(args.accept_license),
        "artifact_sha256": digest,
        "normalized_record_count": len(records),
        "seed": seed,
        "smoke_sample_ids": smoke,
        "release_sample_ids": release,
    }
    lock_dir = (ROOT / args.lock_dir).resolve()
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{dataset['name']}-{dataset['version']}.lock.json"
    lock["lock_path"] = lock_path.relative_to(ROOT).as_posix()
    lock_path.write_text(
        json.dumps(lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(lock, ensure_ascii=False, indent=2))
    return 0


def _write_jsonl(path: Path, records) -> None:
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records),
        encoding="utf-8",
    )


if __name__ == "__main__":
    raise SystemExit(main())
