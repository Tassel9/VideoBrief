from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from evaluation.document_benchmark_metrics import BenchmarkObservation
from evaluation.document_benchmark_models import DocumentBenchmarkCase, EvidenceRef
from evaluation.ragas_evaluator import RagasConfig, RagasEvaluationResult
from scripts.run_document_benchmark import (
    _apply_human_reviews,
    _apply_ragas_scores,
    _apply_semantic_judges,
    _cached_upload_error,
    _compare,
    _ensure_upload_attached,
    _looks_like_refusal,
    _metric_objects,
    _normalize_sources,
    _row,
    _write_phase_checkpoint,
    _git_version,
    _validate_judge_independence,
    _validate_ragas_independence,
    _assert_isolated_environment,
    _assert_release_reproducibility,
)


def _case() -> DocumentBenchmarkCase:
    return DocumentBenchmarkCase(
        case_id="case-1",
        dataset="DocFlow-Paired-Bench",
        dataset_version="paired-v1",
        split="frozen_baseline",
        language="zh",
        modality="docx",
        quality_level="native",
        source_group_id="group-1",
        input_file="source.docx",
        input_sha256="a" * 64,
        question="金额是多少？",
        answer_type="number",
        gold_answers=("120",),
        numeric_tolerance=0,
        expected_source_ids=("source:group-1:docx",),
        gold_facts=("total=120",),
        evidence_refs=(EvidenceRef("source:group-1:docx", paragraph_index=1),),
    )


class _AlwaysPassJudge:
    model = "fake-judge"

    async def judge(self, payload):
        return {"verdict": True, "score": 1.0, "faithfulness": 1.0, "reason": "supported"}


class _FailingJudge:
    model = "fake-judge"

    async def judge(self, payload):
        raise TimeoutError("provider timeout")


class _FakeRagasEvaluator:
    version = "0.4.3-test"
    config = RagasConfig(
        base_url="https://eval.invalid/v1",
        api_key="secret",
        model="ragas-judge",
        provider="openai",
        metrics=("faithfulness", "context_precision", "context_recall", "factual_correctness"),
    )

    def __init__(self):
        self.calls = []

    async def evaluate(self, sample):
        self.calls.append(sample)
        return RagasEvaluationResult(
            scores={
                "faithfulness": 0.9,
                "context_precision": 0.8,
                "context_recall": 0.7,
                "factual_correctness": 0.6,
            },
            latency_ms=12.5,
        )


class _AttachResponse:
    def raise_for_status(self):
        return None


class _AttachClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, json):
        self.calls.append((url, json))
        return _AttachResponse()


class DocumentBenchmarkRunnerTests(unittest.IsolatedAsyncioTestCase):
    def test_release_human_review_requires_two_reviewers_and_adjudication(self):
        case = _case()
        rows = [_row(case, BenchmarkObservation(case_id=case.case_id, status="success"))]
        with tempfile.TemporaryDirectory() as tmp:
            review_path = Path(tmp) / "reviews.jsonl"
            review_path.write_text(json.dumps({
                "case_id": case.case_id,
                "human_review": {
                    "reviews": [
                        {"reviewer": "reviewer-a", "verdict": True, "accuracy": 1},
                        {"reviewer": "reviewer-b", "verdict": False, "accuracy": 0},
                    ],
                    "adjudication": {"reviewer": "reviewer-c", "verdict": True},
                },
            }) + "\n", encoding="utf-8")

            _apply_human_reviews(rows, review_path, require_dual=True)

        review = rows[0]["observation"]["human_review"]
        self.assertEqual(review["reviewers"], ["reviewer-a", "reviewer-b"])
        self.assertTrue(review["verdict"])
        self.assertEqual(review["accuracy"], 0.5)

    def test_release_human_review_rejects_one_reviewer(self):
        case = _case()
        rows = [_row(case, BenchmarkObservation(case_id=case.case_id, status="success"))]
        with tempfile.TemporaryDirectory() as tmp:
            review_path = Path(tmp) / "reviews.jsonl"
            review_path.write_text(json.dumps({
                "case_id": case.case_id,
                "human_review": {"reviewer": "reviewer-a", "verdict": True},
            }) + "\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                _apply_human_reviews(rows, review_path, require_dual=True)

    def test_cached_stable_ingest_failure_preserves_error_code(self):
        error = _cached_upload_error({
            "error_code": "DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED",
            "error_message": "over budget",
        })
        self.assertEqual(error.error_code, "DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED")
        self.assertEqual(str(error), "over budget")

    def test_runner_recognizes_conflict_refusal_wording(self):
        self.assertTrue(_looks_like_refusal("正文与附录冲突，无法给出一个唯一状态。"))

    def test_source_normalization_only_maps_the_uploaded_asset(self):
        case = _case()
        normalized, leaked = _normalize_sources(
            [
                {"doc_id": "doc-right", "content": "total 120", "locator": {"paragraph_index": 1}},
                {"doc_id": "doc-wrong", "content": "other tenant content"},
            ],
            case,
            {"doc_id": "doc-right"},
        )

        self.assertEqual(normalized[0]["source_id"], "source:group-1:docx")
        self.assertNotEqual(normalized[1].get("source_id"), "source:group-1:docx")
        self.assertTrue(leaked)

    async def test_reused_document_is_attached_to_each_isolated_repeat_conversation(self):
        client = _AttachClient()
        uploaded = {"doc_id": "doc-1", "attached_convs": {"conv-r1"}}

        await _ensure_upload_attached(client, uploaded, "conv-r2")
        await _ensure_upload_attached(client, uploaded, "conv-r2")

        self.assertEqual(client.calls, [("/documents/doc-1/attach", {"conv_id": "conv-r2"})])
        self.assertEqual(uploaded["attached_convs"], {"conv-r1", "conv-r2"})

    async def test_reused_photo_is_attached_without_repeating_ocr(self):
        client = _AttachClient()
        uploaded = {"media_id": "media-1", "attached_convs": {"conv-q1"}}

        await _ensure_upload_attached(client, uploaded, "conv-q2")

        self.assertEqual(client.calls, [("/media/media-1/attach", {"conv_id": "conv-q2"})])
        self.assertEqual(uploaded["attached_convs"], {"conv-q1", "conv-q2"})

    async def test_semantic_judge_runs_once_per_case_across_query_repetitions(self):
        case = _case()
        rows = [
            _row(case, BenchmarkObservation(
                case_id=case.case_id,
                status="success",
                answer=answer,
                retrieved=({"source_id": "source:group-1:docx", "content": "total 120"},),
            ))
            for answer in ("120", "120", "The amount is 120")
        ]

        with patch("scripts.run_document_benchmark.OpenAICompatibleSemanticJudge", return_value=_AlwaysPassJudge()):
            await _apply_semantic_judges(rows)

        for row in rows:
            judge = row["observation"]["semantic_judge"]
            self.assertTrue(judge["verdict"])
            self.assertEqual(judge["agreement"], 3)
            self.assertEqual(judge["basis"], "majority_answer_across_query_repetitions")
            self.assertEqual(row["scores"]["semantic_faithfulness"]["value"], 1.0)

    async def test_semantic_judge_failure_is_reported_without_aborting_cases(self):
        case = _case()
        rows = [_row(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="120",
            retrieved=({"source_id": "source:group-1:docx", "content": "total 120"},),
        ))]

        with patch("scripts.run_document_benchmark.OpenAICompatibleSemanticJudge", return_value=_FailingJudge()):
            config = await _apply_semantic_judges(rows)

        self.assertEqual(config["failure_count"], 1)
        self.assertEqual(rows[0]["observation"]["semantic_judge"]["error_code"], "SEMANTIC_JUDGE_FAILED")
        self.assertIsNone(rows[0]["scores"]["semantic_faithfulness"]["value"])

    async def test_ragas_runs_once_per_case_and_updates_separate_metrics(self):
        case = _case()
        rows = [
            _row(case, BenchmarkObservation(
                case_id=case.case_id,
                status="success",
                answer=answer,
                retrieved=({"source_id": "source:group-1:docx", "content": "total 120"},),
            ))
            for answer in ("120", "120", "The amount is 120")
        ]
        evaluator = _FakeRagasEvaluator()

        config = await _apply_ragas_scores(rows, evaluator=evaluator)

        self.assertEqual(len(evaluator.calls), 1)
        self.assertEqual(config["evaluated_case_count"], 1)
        self.assertEqual(config["failure_count"], 0)
        for row in rows:
            self.assertEqual(row["scores"]["ragas_faithfulness"]["value"], 0.9)
            self.assertEqual(row["scores"]["ragas_context_precision"]["value"], 0.8)
            self.assertEqual(row["observation"]["ragas"]["version"], "0.4.3-test")

    def test_metric_objects_ignores_serialized_status_field(self):
        case = _case()
        row = _row(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="120",
        ))

        metrics = _metric_objects(row["scores"])

        self.assertEqual(metrics["answer_accuracy"].value, 1.0)

    def test_phase_checkpoint_is_written_atomically(self):
        case = _case()
        rows = [_row(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="120",
        ))]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "report"

            _write_phase_checkpoint(
                output,
                "ragas",
                rows,
                {"failure_count": 0},
                {"version": "0.4.3"},
            )

            payload = json.loads((output / "checkpoint.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["stage"], "ragas")
            self.assertEqual(payload["ragas_config"]["version"], "0.4.3")
            self.assertFalse((output / "checkpoint.json.tmp").exists())

    def test_candidate_comparison_uses_unique_paired_cases_and_returns_hard_gates(self):
        case = _case()
        control_rows = [
            _row(case, BenchmarkObservation(
                case_id=case.case_id,
                status="success",
                answer="0",
                retrieved=({"source_id": "source:group-1:docx", "content": "total 120"},),
                semantic_judge={"faithfulness": 1.0},
            ))
        ]
        candidate_rows = [
            _row(case, BenchmarkObservation(
                case_id=case.case_id,
                status="success",
                answer="120",
                retrieved=({"source_id": "source:group-1:docx", "content": "total 120"},),
                semantic_judge={"faithfulness": 1.0},
                cost=0.0001,
                latency_ms=100,
            ))
        ]
        with tempfile.TemporaryDirectory() as tmp:
            report_dir = Path(tmp)
            summary_path = report_dir / "summary.json"
            summary_path.write_text(json.dumps({
                "metadata": {
                    "case_hash": "same-hash",
                    "query_latency_p95_ms": {"value": 100},
                    "answer_cost_mean_per_case_usd": 0.0001,
                },
                "overall": {},
            }), encoding="utf-8")
            (report_dir / "cases.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in control_rows), encoding="utf-8"
            )

            comparison, gates = _compare(
                str(summary_path),
                "same-hash",
                {},
                candidate_rows,
                candidate_p95_ms=100,
                candidate_cost=0.0001,
            )

        self.assertEqual(comparison["status"], "ok")
        self.assertEqual(comparison["paired_case_count"], 1)
        self.assertGreater(comparison["macro_delta"], 0)
        self.assertTrue(all(gate.passed for gate in gates))

    def test_candidate_comparison_refuses_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary_path = Path(tmp) / "summary.json"
            summary_path.write_text(json.dumps({"metadata": {"case_hash": "old"}}), encoding="utf-8")
            comparison, gates = _compare(
                str(summary_path),
                "new",
                {},
                [],
                candidate_p95_ms=None,
                candidate_cost=None,
            )
        self.assertEqual(comparison["status"], "hash_mismatch")
        self.assertFalse(gates[0].passed)

    @patch.dict("os.environ", {"DOCUMENT_EVAL_CODE_VERSION": "commit-under-test"})
    def test_explicit_code_version_is_used_in_container(self):
        self.assertEqual(_git_version(), "commit-under-test")

    @patch.dict("os.environ", {
        "DOCFLOW_EVALUATION_MODE": "1",
        "DOCFLOW_RELATIONAL_BACKEND": "mysql",
        "DOCFLOW_MYSQL_DATABASE": "docflow_eval",
        "CHROMA_PATH": "/app/data/evaluation/chroma-eval",
        "BM25_INDEX_PATH": "/app/data/evaluation/bm25-eval",
        "REDIS_STREAM": "docflow:evaluation:jobs",
    }, clear=True)
    def test_isolated_environment_uses_mysql_namespace(self):
        _assert_isolated_environment()

    @patch.dict("os.environ", {
        "DOCFLOW_EVALUATION_MODE": "1",
        "DOCFLOW_RELATIONAL_BACKEND": "sqlite",
        "DOCFLOW_MYSQL_DATABASE": "docflow_eval",
        "CHROMA_PATH": "/app/data/evaluation/chroma-eval",
        "BM25_INDEX_PATH": "/app/data/evaluation/bm25-eval",
        "REDIS_STREAM": "docflow:evaluation:jobs",
    }, clear=True)
    def test_isolated_environment_rejects_sqlite_backend(self):
        with self.assertRaises(SystemExit):
            _assert_isolated_environment()

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_ANSWER_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_ANSWER_MODEL": "deepseek-v4",
        "DOCUMENT_EVAL_JUDGE_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_JUDGE_MODEL": "judge-v1",
        "DOCUMENT_EVAL_JUDGE_BASE_URL": "https://judge.invalid",
        "DOCUMENT_EVAL_JUDGE_API_KEY": "secret",
    }, clear=True)
    def test_release_rejects_same_provider_self_evaluation(self):
        with self.assertRaises(SystemExit):
            _validate_judge_independence("release", True)

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_ANSWER_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_ANSWER_MODEL": "deepseek-v4",
        "DOCUMENT_EVAL_JUDGE_PROVIDER": "openai",
        "DOCUMENT_EVAL_JUDGE_MODEL": "gpt-5-mini",
        "DOCUMENT_EVAL_JUDGE_BASE_URL": "https://judge.invalid",
        "DOCUMENT_EVAL_JUDGE_API_KEY": "secret",
    }, clear=True)
    def test_release_accepts_independent_provider_and_model(self):
        self.assertTrue(_validate_judge_independence("release", True))

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_ANSWER_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_ANSWER_MODEL": "deepseek-v4",
        "DOCUMENT_EVAL_RAGAS_PROVIDER": "openai",
        "DOCUMENT_EVAL_RAGAS_MODEL": "gpt-5-mini",
        "DOCUMENT_EVAL_RAGAS_BASE_URL": "https://ragas.invalid",
        "DOCUMENT_EVAL_RAGAS_API_KEY": "secret",
    }, clear=True)
    def test_release_accepts_independent_ragas_evaluator(self):
        self.assertTrue(_validate_ragas_independence("release", True))

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_ANSWER_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_ANSWER_MODEL": "deepseek-v4",
        "DOCUMENT_EVAL_RAGAS_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_RAGAS_MODEL": "deepseek-v4",
        "DOCUMENT_EVAL_RAGAS_BASE_URL": "https://ragas.invalid",
        "DOCUMENT_EVAL_RAGAS_API_KEY": "secret",
    }, clear=True)
    def test_release_rejects_ragas_self_evaluation(self):
        with self.assertRaises(SystemExit):
            _validate_ragas_independence("release", True)

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_IMAGE_DIGEST": "sha256:" + "a" * 64,
        "DOCUMENT_INDEX_HASH": "index-sha256-value",
        "DOCUMENT_EVAL_ANSWER_PROMPT_VERSION": "answer-v3",
    }, clear=True)
    @patch("scripts.run_document_benchmark._git_version", return_value="clean-commit")
    def test_release_reproducibility_requires_clean_commit_and_fixed_hashes(self, _git):
        with tempfile.TemporaryDirectory() as tmp:
            cases = Path(tmp) / "cases.jsonl"
            cases.write_text("{}\n", encoding="utf-8")
            _assert_release_reproducibility(cases)

        with patch("scripts.run_document_benchmark._git_version", return_value="abc-dirty-123"):
            with self.assertRaises(SystemExit):
                _assert_release_reproducibility(cases)


if __name__ == "__main__":
    unittest.main()
