from __future__ import annotations

import unittest

from evaluation.document_benchmark_metrics import (
    BenchmarkObservation,
    aggregate_scores,
    evidence_complexity,
    evidence_complexity_audit,
    evaluate_release_gates,
    metric_contract_for_datasets,
    paired_bootstrap_ci,
    score_case,
)
from evaluation.document_benchmark_models import DocumentBenchmarkCase, EvidenceRef
from evaluation.document_benchmark_judge import (
    OpenAICompatibleSemanticJudge,
    judge_three_times,
    select_human_review_cases,
)


class DocumentBenchmarkMetricsTests(unittest.TestCase):
    def _case(self, *, no_answer=False):
        return DocumentBenchmarkCase(
            case_id="case-1",
            dataset="DocFlow-Paired-Bench",
            dataset_version="paired-v1",
            split="frozen_baseline",
            language="zh",
            modality="xlsx",
            quality_level="native",
            source_group_id="group-1",
            input_file="source.xlsx",
            input_sha256="a" * 64,
            question="金额是多少？",
            answer_type="conflict" if no_answer else "number",
            gold_answers=("无法确定",) if no_answer else ("120",),
            numeric_tolerance=0,
            no_answer=no_answer,
            expected_source_ids=() if no_answer else ("source:1",),
            gold_facts=("total=120",),
            evidence_refs=(EvidenceRef("source:1", sheet_name="Budget", cell_range="A3:B3"),),
        )

    def test_deterministic_retrieval_answer_and_locator_metrics(self):
        observation = BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="合计金额为 120。",
            retrieved=({"source_id": "source:1", "content": "Total amount 120"},),
            citations=({"source_id": "source:1", "locator": {"sheet_name": "Budget", "cell_range": "A3:B3"}},),
        )
        scores = score_case(self._case(), observation)
        self.assertEqual(scores["recall_at_5"].value, 1.0)
        self.assertEqual(scores["numeric_accuracy"].value, 1.0)
        self.assertEqual(scores["citation_locator_accuracy"].value, 1.0)
        self.assertIsNone(scores["semantic_faithfulness"].value)
        self.assertIsNone(scores["ragas_faithfulness"].value)

    def test_ragas_metrics_remain_a_separate_scoring_layer(self):
        scores = score_case(self._case(), BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="合计金额为 120。",
            ragas={
                "faithfulness": 0.91,
                "context_precision": 0.82,
                "context_recall": 0.73,
                "factual_correctness": 0.64,
            },
        ))

        self.assertEqual(scores["ragas_faithfulness"].value, 0.91)
        self.assertEqual(scores["ragas_context_precision"].value, 0.82)
        self.assertEqual(scores["ragas_context_recall"].value, 0.73)
        self.assertEqual(scores["ragas_factual_correctness"].value, 0.64)

    def test_na_metrics_do_not_enter_denominator(self):
        scores = score_case(self._case(no_answer=True), BenchmarkObservation(
            case_id="case-1", status="success", answer="无法确定，存在冲突", abstained=True,
        ))
        aggregate = aggregate_scores([scores])
        self.assertIsNone(aggregate["recall_at_5"].value)
        self.assertEqual(aggregate["refusal_accuracy"].denominator, 1)

    def test_paired_bootstrap_is_deterministic(self):
        first = paired_bootstrap_ci([0.5, 0.6, 0.7], [0.6, 0.7, 0.8], iterations=200, seed=7)
        second = paired_bootstrap_ci([0.5, 0.6, 0.7], [0.6, 0.7, 0.8], iterations=200, seed=7)
        self.assertEqual(first, second)
        self.assertGreater(first[1], 0)

    def test_verbose_short_answer_is_scored_by_gold_containment(self):
        payload = self._case().to_dict()
        payload.update({
            "answer_type": "text",
            "gold_answers": ["DF-2027-001"],
            "gold_facts": ["policy_code=DF-2027-001"],
        })
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="The policy code is DF-2027-001, as shown in the document.",
        ))
        self.assertEqual(scores["answer_accuracy"].value, 1.0)

    def test_refusal_that_repeats_gold_values_is_not_accurate(self):
        payload = self._case().to_dict()
        payload.update({
            "answer_type": "text",
            "gold_answers": ["供应链中心 华南"],
            "gold_facts": ["owner=供应链中心", "region=华南"],
        })
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="现有证据无法确证供应链中心负责华南，不能建立对应关系。",
        ))
        self.assertEqual(scores["answer_accuracy"].value, 0.0)

    def test_two_conflicting_statuses_counts_as_refusal_for_no_answer_case(self):
        scores = score_case(self._case(no_answer=True), BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer='该规则存在两个状态：正文状态为"生效"，附录状态为"暂停"。',
        ))

        self.assertEqual(scores["answer_accuracy"].value, 1.0)
        self.assertEqual(scores["refusal_accuracy"].value, 1.0)

    def test_rubric_answer_keeps_deterministic_and_semantic_layers_separate(self):
        payload = self._case().to_dict()
        payload.update({
            "answer_type": "rubric",
            "gold_answers": ["Response should indicate that the result is six."],
            "gold_facts": [],
        })
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="The result is 6.",
            semantic_judge={"score": 1.0, "faithfulness": 1.0},
        ))
        self.assertIsNone(scores["answer_accuracy"].value)
        self.assertIsNone(scores["exact_match"].value)
        self.assertEqual(scores["semantic_answer_accuracy"].value, 1.0)

        aggregate = aggregate_scores([scores])
        gates = evaluate_release_gates({"xlsx": aggregate})
        answer_gate = next(gate for gate in gates if gate.name == "xlsx.semantic_answer_accuracy")
        self.assertTrue(answer_gate.passed)

    def test_list_answer_requires_all_gold_fact_values(self):
        payload = self._case().to_dict()
        payload.update({
            "answer_type": "list",
            "gold_answers": ["East, 1073"],
            "gold_facts": ["region=East", "base_amount=1073"],
        })
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="The region is East. The base amount is 1073.",
        ))
        self.assertEqual(scores["answer_accuracy"].value, 1.0)

    def test_duplicate_chunks_do_not_push_ndcg_above_one(self):
        scores = score_case(self._case(), BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="120",
            retrieved=(
                {"source_id": "source:1", "content": "120"},
                {"source_id": "source:1", "content": "120"},
                {"source_id": "source:1", "content": "120"},
            ),
        ))
        self.assertEqual(scores["ndcg_at_5"].value, 1.0)

    def test_requested_top_k_metrics_do_not_pretend_unrequested_depth_was_measured(self):
        observation = BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="120",
            retrieved=({"source_id": "source:1", "content": "total 120"},),
            retrieval_top_k=3,
            retrieval_candidate_k=12,
        )

        scores = score_case(self._case(), observation)

        self.assertEqual(scores["context_recall_at_3"].value, 1.0)
        self.assertEqual(scores["context_recall_at_requested_k"].value, 1.0)
        self.assertIsNone(scores["context_recall_at_5"].value)
        self.assertIn("top_k=3", scores["context_recall_at_5"].reason)

    def test_evidence_complexity_audit_rejects_a_single_and_two_evidence_only_set(self):
        single = self._case()
        payload = single.to_dict()
        payload.update({
            "case_id": "case-multi",
            "tags": ["multi_evidence"],
            "evidence_refs": [
                {"source_id": "source:1", "sheet_name": "A", "cell_range": "A1:B1"},
                {"source_id": "source:1", "sheet_name": "B", "cell_range": "A1:B1"},
            ],
        })
        multi = DocumentBenchmarkCase.from_dict(payload)

        audit = evidence_complexity_audit([single, multi])

        self.assertEqual(evidence_complexity(single), "single_chunk")
        self.assertEqual(evidence_complexity(multi), "multi_chunk")
        self.assertIn("no_cross_section_cases", audit["warnings"])
        self.assertFalse(audit["supports_top_k_selection_claim"])

    def test_source_only_evidence_does_not_fake_locator_accuracy(self):
        payload = self._case().to_dict()
        payload["evidence_refs"] = [{"source_id": "source:1"}]
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="120",
            citations=({"source_id": "source:1"},),
        ))
        self.assertIsNone(scores["citation_locator_accuracy"].value)

        aggregate = aggregate_scores([scores])
        gates = evaluate_release_gates({"photo": aggregate})
        locator = next(gate for gate in gates if gate.name == "photo.citation_locator_accuracy")
        self.assertEqual(locator.status, "not_applicable")
        self.assertFalse(locator.hard)

    def test_ocb_without_gold_evidence_does_not_fake_retrieval_scores(self):
        payload = self._case().to_dict()
        payload.update({
            "dataset": "OfficeComprehensionBenchmark",
            "gold_facts": [],
            "evidence_refs": [],
        })
        case = DocumentBenchmarkCase.from_dict(payload)
        scores = score_case(case, BenchmarkObservation(
            case_id=case.case_id,
            status="success",
            answer="120",
            retrieved=({"source_id": "source:1", "content": "anything"},),
        ))
        self.assertIsNone(scores["recall_at_5"].value)
        self.assertIsNone(scores["precision_at_5"].value)

    def test_ocb_contract_uses_semantic_answer_and_marks_missing_judge_invalid(self):
        scores = score_case(self._case(), BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="120",
        ))
        aggregate = aggregate_scores([scores])
        gates = evaluate_release_gates(
            {"xlsx": aggregate},
            applicable_metrics=metric_contract_for_datasets(["OfficeComprehensionBenchmark"]),
        )
        semantic = next(gate for gate in gates if gate.name == "xlsx.semantic_answer_accuracy")
        retrieval = next(gate for gate in gates if gate.name == "xlsx.recall_at_5")
        self.assertEqual(semantic.status, "invalid")
        self.assertTrue(semantic.hard)
        self.assertEqual(retrieval.status, "not_applicable")
        self.assertFalse(retrieval.hard)

    def test_conflict_wording_counts_as_refusal(self):
        scores = score_case(self._case(no_answer=True), BenchmarkObservation(
            case_id="case-1",
            status="success",
            answer="正文与附录存在冲突，因此无法给出一个唯一状态。",
        ))
        self.assertEqual(scores["refusal_accuracy"].value, 1.0)

    def test_refusal_accuracy_scores_the_answer_not_retrieval_answerability(self):
        conflict = score_case(self._case(no_answer=True), BenchmarkObservation(
            case_id="case-1", status="success", answer="The status is active.", answerability="conflict",
        ))
        sufficient = score_case(self._case(no_answer=True), BenchmarkObservation(
            case_id="case-1", status="success", answer="无法确定。", answerability="sufficient",
        ))
        self.assertEqual(conflict["refusal_accuracy"].value, 0.0)
        self.assertEqual(sufficient["refusal_accuracy"].value, 1.0)

    def test_human_review_selection_includes_refusals_and_failures(self):
        selected = select_human_review_cases([
            {"case": {"case_id": "a", "modality": "docx", "no_answer": False}, "observation": {"status": "success"}},
            {"case": {"case_id": "b", "modality": "docx", "no_answer": True}, "observation": {"status": "success"}},
            {"case": {"case_id": "c", "modality": "xlsx", "no_answer": False}, "observation": {"status": "failed"}},
        ])
        self.assertIn("b", selected)
        self.assertIn("c", selected)


class _FakeJudge:
    def __init__(self):
        self.index = 0

    async def judge(self, payload):
        values = [
            {"verdict": True, "score": 0.9, "faithfulness": 1.0},
            {"verdict": False, "score": 0.2, "faithfulness": 0.5},
            {"verdict": True, "score": 0.8, "faithfulness": 1.0},
        ]
        value = values[self.index]
        self.index += 1
        return value


class DocumentBenchmarkJudgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_run_judge_uses_majority(self):
        result = await judge_three_times(_FakeJudge(), {"question": "q"})
        self.assertTrue(result.verdict)
        self.assertEqual(result.agreement, 2)
        self.assertAlmostEqual(result.faithfulness, 2.5 / 3)

    def test_strict_judge_schema_rejects_markdown_missing_and_extra_fields(self):
        valid = '{"verdict":true,"score":0.9,"faithfulness":1.0,"reason":"supported"}'
        self.assertTrue(OpenAICompatibleSemanticJudge._strict_result(valid)["verdict"])
        for invalid in (
            "```json\n" + valid + "\n```",
            '{"verdict":true,"score":0.9,"reason":"missing"}',
            '{"verdict":true,"score":0.9,"faithfulness":1.0,"reason":"ok","analysis":"leak"}',
        ):
            with self.assertRaises((ValueError, __import__("json").JSONDecodeError)):
                OpenAICompatibleSemanticJudge._strict_result(invalid)


if __name__ == "__main__":
    unittest.main()
