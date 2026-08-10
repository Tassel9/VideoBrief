from __future__ import annotations

import importlib.util
import unittest

from evaluation.ragas_evaluator import (
    RagasConfig,
    RagasEvaluator,
    RagasSample,
    build_ragas_sample,
)


class _MetricResult:
    def __init__(self, value):
        self.value = value


class _Scorer:
    def __init__(self, value=1.0, error=None):
        self.value = value
        self.error = error
        self.calls = []

    async def ascore(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return _MetricResult(self.value)


def _config(metrics):
    return RagasConfig(
        base_url="https://eval.invalid/v1",
        api_key="secret",
        model="judge-model",
        provider="independent",
        metrics=metrics,
    )


class RagasEvaluatorTests(unittest.IsolatedAsyncioTestCase):
    def test_installed_ragas_collections_api_is_importable(self):
        if importlib.util.find_spec("ragas") is None:
            self.skipTest("optional Ragas evaluation dependencies are not installed")

        from ragas.metrics.collections import (
            ContextPrecision,
            ContextRecall,
            Faithfulness,
            FactualCorrectness,
        )

        self.assertTrue(all((
            Faithfulness,
            ContextPrecision,
            ContextRecall,
            FactualCorrectness,
        )))

    def test_build_sample_maps_docflow_case_and_sources(self):
        sample = build_ragas_sample(
            {
                "question": "金额是多少？",
                "gold_answers": ["120"],
                "gold_facts": ["total=120", "120"],
                "no_answer": False,
            },
            {
                "answer": "金额为 120。",
                "retrieved": [
                    {"content": "预算表显示 total=120"},
                    {"content_preview": "第二个证据"},
                    {"content": ""},
                ],
            },
        )

        self.assertEqual(sample.user_input, "金额是多少？")
        self.assertEqual(sample.response, "金额为 120。")
        self.assertEqual(sample.retrieved_contexts, ("预算表显示 total=120", "第二个证据"))
        self.assertEqual(sample.reference, "120\ntotal=120")

    async def test_collection_metrics_receive_their_required_arguments(self):
        scorers = {
            "faithfulness": _Scorer(0.9),
            "context_precision": _Scorer(0.8),
            "context_recall": _Scorer(0.7),
            "factual_correctness": _Scorer(0.6),
        }
        evaluator = RagasEvaluator(_config(tuple(scorers)), scorers=scorers)
        result = await evaluator.evaluate(RagasSample(
            user_input="q",
            response="a",
            retrieved_contexts=("context",),
            reference="reference",
        ))

        self.assertEqual(result.scores, {
            "faithfulness": 0.9,
            "context_precision": 0.8,
            "context_recall": 0.7,
            "factual_correctness": 0.6,
        })
        self.assertEqual(
            set(scorers["faithfulness"].calls[0]),
            {"user_input", "response", "retrieved_contexts"},
        )
        self.assertEqual(
            set(scorers["context_precision"].calls[0]),
            {"user_input", "reference", "retrieved_contexts"},
        )
        self.assertEqual(
            set(scorers["factual_correctness"].calls[0]),
            {"response", "reference"},
        )

    async def test_refusal_skips_context_metrics_but_scores_factual_correctness(self):
        scorers = {
            "faithfulness": _Scorer(),
            "context_precision": _Scorer(),
            "context_recall": _Scorer(),
            "factual_correctness": _Scorer(0.75),
        }
        evaluator = RagasEvaluator(_config(tuple(scorers)), scorers=scorers)
        result = await evaluator.evaluate(RagasSample(
            user_input="q",
            response="无法确定。",
            retrieved_contexts=("conflicting evidence",),
            reference="无法确定",
            no_answer=True,
        ))

        self.assertEqual(result.scores["factual_correctness"], 0.75)
        self.assertIsNone(result.scores["faithfulness"])
        self.assertIn("faithfulness", result.not_applicable)
        self.assertEqual(scorers["faithfulness"].calls, [])

    async def test_metric_failure_is_isolated_and_reported(self):
        scorers = {
            "faithfulness": _Scorer(error=TimeoutError("slow provider")),
            "factual_correctness": _Scorer(1.0),
        }
        evaluator = RagasEvaluator(_config(tuple(scorers)), scorers=scorers)
        result = await evaluator.evaluate(RagasSample(
            user_input="q", response="a", retrieved_contexts=("c",), reference="r",
        ))

        self.assertTrue(result.failed)
        self.assertIsNone(result.scores["faithfulness"])
        self.assertEqual(result.scores["factual_correctness"], 1.0)
        self.assertIn("TimeoutError", result.errors["faithfulness"])

    async def test_non_finite_score_is_rejected(self):
        scorers = {"faithfulness": _Scorer(float("nan"))}
        evaluator = RagasEvaluator(_config(tuple(scorers)), scorers=scorers)

        result = await evaluator.evaluate(RagasSample(
            user_input="q", response="a", retrieved_contexts=("c",), reference="r",
        ))

        self.assertTrue(result.failed)
        self.assertIsNone(result.scores["faithfulness"])
        self.assertIn("out-of-range", result.errors["faithfulness"])


if __name__ == "__main__":
    unittest.main()
