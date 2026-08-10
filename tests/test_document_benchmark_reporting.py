from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from evaluation.document_benchmark_metrics import GateResult, MetricValue
from evaluation.document_benchmark_reporting import write_benchmark_report


class DocumentBenchmarkReportingTests(unittest.TestCase):
    def test_report_includes_ragas_aggregate_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = write_benchmark_report(
                Path(tmp) / "report",
                metadata={
                    "profile": "nightly",
                    "run_id": "ragas-test",
                    "case_hash": "abc",
                    "judge_independent": True,
                    "ragas_enabled": True,
                    "ragas_independent": True,
                    "ragas_version": "0.4.3",
                },
                overall={"ragas_faithfulness": MetricValue(0.8, 1)},
                by_modality={},
                gates=[GateResult("ragas_failures", True, 0.0, "==", 0.0)],
                cases=[{
                    "case": {"case_id": "case-1", "modality": "docx", "no_answer": False},
                    "observation": {"status": "success", "human_review": {}},
                    "scores": {"answer_accuracy": {"value": 1.0}},
                }],
            )

            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["overall"]["ragas_faithfulness"]["value"], 0.8)
            self.assertEqual(summary["metadata"]["ragas_version"], "0.4.3")
            self.assertTrue(summary["release_eligible"])

    def test_release_is_not_eligible_with_non_independent_ragas_evaluator(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = write_benchmark_report(
                Path(tmp) / "report",
                metadata={
                    "profile": "release",
                    "run_id": "ragas-test",
                    "case_hash": "abc",
                    "judge_independent": True,
                    "ragas_enabled": True,
                    "ragas_independent": False,
                },
                overall={},
                by_modality={},
                gates=[],
                cases=[],
            )

            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertFalse(summary["release_eligible"])


if __name__ == "__main__":
    unittest.main()
