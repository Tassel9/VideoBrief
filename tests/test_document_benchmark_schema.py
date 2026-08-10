from __future__ import annotations

import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml

from evaluation.document_benchmark_models import (
    BenchmarkSchemaError,
    DocumentBenchmarkCase,
    adapt_legacy_case,
    benchmark_case_hash,
    file_sha256,
    validate_partition_isolation,
)
from evaluation.paired_bench_spec import QUESTION_CATEGORY_COUNTS, build_source_packs
from scripts.generate_document_paired_bench import _evidence_refs, _write_xlsx


def _case(case_id="case-1", group="group-1", split="frozen_baseline"):
    return DocumentBenchmarkCase(
        case_id=case_id,
        dataset="DocFlow-Paired-Bench",
        dataset_version="paired-v1",
        split=split,
        language="zh",
        modality="docx",
        quality_level="native",
        source_group_id=group,
        input_file="group/source.docx",
        input_sha256="a" * 64,
        question="编号是什么？",
        answer_type="text",
        gold_answers=("DF-1",),
    )


class DocumentBenchmarkSchemaTests(unittest.TestCase):
    def test_paired_spec_has_locked_counts(self):
        packs = build_source_packs()
        self.assertEqual(len(packs), 30)
        self.assertEqual(sum(pack.language == "zh" for pack in packs), 21)
        self.assertEqual(sum(pack.language == "en" for pack in packs), 9)
        questions = [question for pack in packs for question in pack.questions]
        actual = {name: sum(question["category"] == name for question in questions) for name in QUESTION_CATEGORY_COUNTS}
        self.assertEqual(actual, QUESTION_CATEGORY_COUNTS)
        self.assertEqual(len(questions) * 5, 600)

    def test_source_group_cannot_cross_splits(self):
        with self.assertRaises(BenchmarkSchemaError):
            validate_partition_isolation([
                _case("case-1", "shared", "experience_build"),
                _case("case-2", "shared", "frozen_baseline"),
            ])

    def test_public_data_cannot_enter_self_evolution(self):
        payload = _case().to_dict()
        payload.update({"dataset": "XFUND", "split": "experience_build"})
        with self.assertRaises(BenchmarkSchemaError):
            DocumentBenchmarkCase.from_dict(payload)

    def test_legacy_case_adapter_preserves_old_retrieval_ids(self):
        case = adapt_legacy_case({
            "id": "legacy-1",
            "query": "test",
            "expected_doc_ids": ["doc-a"],
            "gold_chunk_ids": ["chunk-a"],
        })
        self.assertEqual(case.split, "regression_forgetting")
        self.assertEqual(case.expected_source_ids, ("doc:doc-a", "chunk:chunk-a"))

    def test_case_hash_is_order_independent(self):
        first = _case("a", "g-a")
        second = _case("b", "g-b")
        self.assertEqual(benchmark_case_hash([first, second]), benchmark_case_hash([second, first]))

    def test_generated_xlsx_is_byte_deterministic(self):
        pack = build_source_packs()[0]
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.xlsx"
            second = Path(tmp) / "second.xlsx"
            _write_xlsx(first, pack)
            _write_xlsx(second, pack)
            self.assertEqual(file_sha256(first), file_sha256(second))
            from openpyxl import load_workbook
            workbook = load_workbook(first, data_only=False, read_only=True)
            self.assertEqual(workbook.active["A2"].value, "制度编号")
            self.assertEqual(workbook.active["A6"].value, "基础金额")
            workbook.close()

    def test_generated_xlsx_evidence_uses_exact_structured_blocks(self):
        pack = build_source_packs()[0]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"XLSX_INGEST_ENABLED": "1"}, clear=False
        ):
            path = Path(tmp) / "source.xlsx"
            _write_xlsx(path, pack)
            refs = _evidence_refs(
                "source:pack:xlsx",
                "xlsx",
                path,
                {"gold_facts": [f"region={pack.region}", f"base_amount={pack.base_amount}"]},
            )

        self.assertEqual({ref.cell_range for ref in refs}, {"A5:B5", "A6:B6"})
        self.assertTrue(all(ref.block_id for ref in refs))

    def test_evaluation_service_inherits_optional_model_environment(self):
        compose_path = Path(__file__).resolve().parents[1] / "docker-compose.evaluation.yml"
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        self.assertEqual(compose["name"], "docflow-evaluation")
        env_files = compose["services"]["docflow-eval"]["env_file"]
        self.assertIn({"path": ".env", "required": False}, env_files)
        self.assertEqual(compose["services"]["docflow-eval"]["image"], "docflow-evaluation:latest")
        self.assertEqual(compose["services"]["benchmark-eval"]["image"], "docflow-evaluation:latest")


if __name__ == "__main__":
    unittest.main()
