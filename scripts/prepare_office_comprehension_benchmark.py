from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.document_benchmark_models import DocumentBenchmarkCase, file_sha256
from evaluation.public_benchmark_manifest import deterministic_sample_ids, load_public_manifest


DATASET_NAME = "OfficeComprehensionBenchmark"
REPO_ID = "microsoft/OfficeComprehensionBenchmark"
QNA_FILE = "data/ocb_qna_data.parquet"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Acquire and normalize the CDLA-permissive hosted XLSX subset of Office Comprehension Benchmark"
    )
    parser.add_argument("--output-dir", default="data/evaluation/public")
    parser.add_argument("--lock-dir", default="config/evaluation/public_document_benchmark_locks")
    parser.add_argument("--manifest", default="config/evaluation/public_document_benchmarks.json")
    parser.add_argument("--revision", default="main")
    args = parser.parse_args()

    try:
        import pyarrow.parquet as parquet
        from huggingface_hub import HfApi, hf_hub_download, list_repo_files
    except ImportError as ex:
        raise SystemExit("install requirements-evaluation.txt before preparing OCB") from ex

    manifest = load_public_manifest(ROOT / args.manifest)
    dataset = next(item for item in manifest["datasets"] if item["name"] == DATASET_NAME)
    if dataset.get("requires_acceptance"):
        raise SystemExit("hosted-only OCB acquisition must not require a click-through license")

    repo_files = set(list_repo_files(REPO_ID, repo_type="dataset", revision=args.revision))
    hosted_names = {
        path.split("/", 1)[1]
        for path in repo_files
        if path.startswith("reference_files/")
    }
    qna_path = Path(hf_hub_download(REPO_ID, QNA_FILE, repo_type="dataset", revision=args.revision))
    source_rows = parquet.read_table(qna_path).to_pylist()
    eligible = [
        row for row in source_rows
        if row.get("file_format") == "xlsx"
        and len(row.get("reference_files") or []) == 1
        and row["reference_files"][0] in hosted_names
    ]
    normalized = [_normalize_row(row, dataset["version"]) for row in eligible]
    normalized.sort(key=lambda item: item["case_id"])
    seed = int(manifest["seed"])
    all_ids = [item["case_id"] for item in normalized]
    smoke_ids = deterministic_sample_ids(all_ids, int(manifest["smoke_size"]), seed)
    release_ids = deterministic_sample_ids(all_ids, int(manifest["release_size"]), seed)
    selected = {item["case_id"]: item for item in normalized if item["case_id"] in set(release_ids)}

    destination = (ROOT / args.output_dir / DATASET_NAME / dataset["version"]).resolve()
    files_dir = destination / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    downloaded: Dict[str, str] = {}
    for filename in sorted({item["metadata"]["reference_file"] for item in selected.values()}):
        acquired = Path(hf_hub_download(
            REPO_ID,
            f"reference_files/{filename}",
            repo_type="dataset",
            revision=args.revision,
        ))
        target = files_dir / filename
        shutil.copy2(acquired, target)
        downloaded[filename] = file_sha256(target)

    cases = []
    for case_id in release_ids:
        payload = selected[case_id]
        source = destination / payload["input_file"]
        payload["input_sha256"] = file_sha256(source)
        cases.append(DocumentBenchmarkCase.from_dict(payload).to_dict())
    smoke_set = set(smoke_ids)
    smoke_cases = [case for case in cases if case["case_id"] in smoke_set]
    _write_jsonl(destination / "cases.jsonl", cases)
    _write_jsonl(destination / "release_cases.jsonl", cases)
    _write_jsonl(destination / "smoke_cases.jsonl", smoke_cases)

    repo_sha = HfApi().dataset_info(REPO_ID, revision=args.revision).sha
    lock = {
        "dataset": DATASET_NAME,
        "version": dataset["version"],
        "source": dataset["source"],
        "license": dataset["license"],
        "accepted": False,
        "acquisition_scope": "Hugging Face-hosted XLSX artifacts only; URL-referenced and DOCX artifacts excluded",
        "repository_revision": repo_sha,
        "qna_artifact_sha256": file_sha256(qna_path),
        "eligible_record_count": len(normalized),
        "normalized_record_count": len(cases),
        "downloaded_file_sha256": downloaded,
        "downloaded_files_digest": _mapping_digest(downloaded),
        "seed": seed,
        "smoke_sample_ids": smoke_ids,
        "release_sample_ids": release_ids,
        "excluded": {
            "external_url_artifacts": True,
            "non_xlsx_formats": True,
            "reason": "DocFlow evaluates only repository-hosted artifacts whose CDLA/public-source notices are distributed by OCB",
        },
    }
    lock_dir = (ROOT / args.lock_dir).resolve()
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{DATASET_NAME}-{dataset['version']}.lock.json"
    lock["lock_path"] = lock_path.relative_to(ROOT).as_posix()
    lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "destination": str(destination),
        "lock": str(lock_path),
        "eligible": len(normalized),
        "release": len(cases),
        "smoke": len(smoke_cases),
        "files": len(downloaded),
    }, ensure_ascii=False, indent=2))
    return 0


def _normalize_row(row: Dict[str, Any], version: str) -> Dict[str, Any]:
    filename = str(row["reference_files"][0])
    question = str(row.get("question") or "").strip()
    digest = hashlib.sha256(f"{filename}\n{question}".encode("utf-8")).hexdigest()[:20]
    assertions = [str(value).strip() for value in row.get("expected_assertions") or [] if str(value).strip()]
    return {
        "schema_version": "multidoc-eval-v1",
        "case_id": f"ocb-{digest}",
        "dataset": DATASET_NAME,
        "dataset_version": version,
        "split": "release",
        "language": "en",
        "modality": "xlsx",
        "quality_level": "native-hosted",
        "source_group_id": f"ocb-file-{hashlib.sha256(filename.encode('utf-8')).hexdigest()[:16]}",
        "input_file": f"files/{filename}",
        "input_sha256": "",
        "question": question,
        "answer_type": "rubric",
        "gold_answers": assertions,
        "no_answer": False,
        "expected_source_ids": [f"source:ocb:{hashlib.sha256(filename.encode('utf-8')).hexdigest()[:16]}"],
        "gold_facts": [],
        "evidence_refs": [],
        "tags": ["public_benchmark", "office", "xlsx", str(row.get("track") or "")],
        "difficulty": "hard",
        "requires_ocr": False,
        "metadata": {
            "allow_self_evolution": False,
            "reference_file": filename,
            "track": row.get("track"),
            "feature": row.get("feature"),
            "domain": row.get("domain"),
            "app_type": row.get("app_type"),
            "assertion_weights": row.get("weights") or [],
            "gold_semantics": "expected_assertions",
        },
    }


def _write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )


def _mapping_digest(values: Dict[str, str]) -> str:
    payload = json.dumps(values, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
