from __future__ import annotations

import json
import tempfile
import tarfile
import unittest
import zipfile
from pathlib import Path

from evaluation.public_benchmark_manifest import (
    DatasetIntegrityError,
    DatasetLicenseError,
    deterministic_sample_ids,
    load_public_manifest,
    require_license_acceptance,
    safe_extract_archive,
    verify_sha256,
)
from evaluation.document_benchmark_models import DocumentBenchmarkCase, file_sha256
from scripts.audit_public_document_benchmarks import _audit_dataset


ROOT = Path(__file__).resolve().parents[1]


class PublicBenchmarkManifestTests(unittest.TestCase):
    def test_manifest_has_six_datasets_and_license_gate(self):
        manifest = load_public_manifest(ROOT / "config/evaluation/public_document_benchmarks.json")
        self.assertEqual(len(manifest["datasets"]), 6)
        xfund = next(item for item in manifest["datasets"] if item["name"] == "XFUND")
        with self.assertRaises(DatasetLicenseError):
            require_license_acceptance(xfund, False)
        require_license_acceptance(xfund, True)
        ocb = next(item for item in manifest["datasets"] if item["name"] == "OfficeComprehensionBenchmark")
        require_license_acceptance(ocb, False)
        docpt = next(item for item in manifest["datasets"] if item["name"] == "DocPTBench")
        with self.assertRaises(DatasetLicenseError):
            require_license_acceptance(docpt, False)

    def test_deterministic_sampling_is_order_independent(self):
        first = deterministic_sample_ids(["c", "a", "b", "d"], 2, 42)
        second = deterministic_sample_ids(["d", "b", "a", "c"], 2, 42)
        self.assertEqual(first, second)

    def test_checksum_and_safe_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "data.json"
            source.write_text(json.dumps({"ok": True}), encoding="utf-8")
            digest = verify_sha256(source, "")
            self.assertEqual(verify_sha256(source, digest), digest)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../escape.txt", "bad")
            with self.assertRaises(DatasetIntegrityError):
                safe_extract_archive(archive, root / "output")
            tar_archive = root / "unsafe.tar"
            escaped = root / "outside.txt"
            escaped.write_text("bad", encoding="utf-8")
            with tarfile.open(tar_archive, "w") as bundle:
                bundle.add(escaped, arcname="../outside.txt")
            with self.assertRaises(DatasetIntegrityError):
                safe_extract_archive(tar_archive, root / "tar-output")

    def test_readiness_audit_rejects_tampered_public_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "data"
            lock_root = root / "locks"
            destination = data_root / "PublicSet" / "v1"
            input_path = destination / "files" / "sample.xlsx"
            input_path.parent.mkdir(parents=True)
            lock_root.mkdir(parents=True)
            input_path.write_bytes(b"original")
            digest = file_sha256(input_path)
            case = DocumentBenchmarkCase(
                case_id="public-1",
                dataset="PublicSet",
                dataset_version="v1",
                split="release",
                language="en",
                modality="xlsx",
                quality_level="native",
                source_group_id="public-group-1",
                input_file="files/sample.xlsx",
                input_sha256=digest,
                question="What is the value?",
                answer_type="rubric",
                gold_answers=("value is present",),
                expected_source_ids=("source:public:1",),
            )
            (destination / "release_cases.jsonl").write_text(
                json.dumps(case.to_dict()) + "\n", encoding="utf-8"
            )
            (lock_root / "PublicSet-v1.lock.json").write_text(
                json.dumps({
                    "dataset": "PublicSet",
                    "version": "v1",
                    "accepted": False,
                    "downloaded_file_sha256": {"sample.xlsx": digest},
                }),
                encoding="utf-8",
            )
            dataset = {
                "name": "PublicSet",
                "version": "v1",
                "source": "https://example.test/public",
                "license": "permissive",
                "requires_acceptance": False,
            }

            self.assertEqual(_audit_dataset(dataset, data_root, lock_root)["status"], "ready")
            input_path.write_bytes(b"tampered")
            result = _audit_dataset(dataset, data_root, lock_root)

            self.assertEqual(result["status"], "invalid")
            self.assertIn("SHA-256 mismatch", result["reason"])


if __name__ == "__main__":
    unittest.main()
