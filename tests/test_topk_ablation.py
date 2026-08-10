from __future__ import annotations

from pathlib import Path

from evaluation.topk_ablation import TopKRun, build_topk_ablation


def _run(top_k: int, *, cross_section: int = 0) -> TopKRun:
    metric = lambda value: {"value": value, "denominator": 2}
    summary = {
        "metadata": {
            "case_hash": "same-cases",
            "answer_model": "answer-model",
            "answer_prompt_version": "1.1.0",
            "retrieval_top_k": top_k,
            "retrieval_candidate_k": top_k * 4,
            "query_latency_p95_ms": metric(1000 + top_k),
            "judge_failure_count": 0,
            "ragas_failure_count": 0,
            "evidence_complexity_audit": {
                "counts": {
                    "single_chunk": 1,
                    "multi_chunk": 1,
                    "cross_section": cross_section,
                    "no_answer": 0,
                },
                "max_gold_evidence_refs": 5 if cross_section else 2,
                "warnings": [] if cross_section else ["no_cross_section_cases"],
            },
        },
        "overall": {
            "recall_at_requested_k": metric(1.0),
            "context_recall_at_requested_k": metric(1.0 if top_k >= 5 else 0.9),
            "context_precision_at_returned": metric(0.9 if top_k == 5 else 0.8),
            "answer_accuracy": metric(1.0),
            "semantic_answer_accuracy": metric(1.0),
            "semantic_faithfulness": metric(1.0),
            "ragas_faithfulness": metric(0.8),
            "ragas_context_precision": metric(0.8),
            "ragas_context_recall": metric(0.95),
            "ragas_factual_correctness": metric(0.82),
        },
        "failure_count": 0,
        "timeout_count": 0,
        "by_evidence_complexity": {},
    }
    cases = [
        {"observation": {"retrieved": [{}] * min(top_k, 2), "retrieval_candidate_k": top_k * 4,
                         "retrieval_trace": {"candidate_pool_count": top_k * 3}}},
        {"observation": {"retrieved": [{}] * min(top_k, 3), "retrieval_candidate_k": top_k * 4,
                         "retrieval_trace": {"candidate_pool_count": top_k * 2}}},
    ]
    return TopKRun(top_k, Path(f"run-{top_k}"), summary, cases)


def test_ablation_keeps_candidate_and_final_k_separate_and_flags_coverage_gap():
    payload = build_topk_ablation([_run(3), _run(5)])

    assert [row["top_k"] for row in payload["runs"]] == [3, 5]
    assert payload["runs"][1]["candidate_k"] == 20
    assert payload["runs"][1]["mean_candidate_pool_count"] == 12.5
    assert payload["recommendation"]["top_k"] == 5
    assert payload["recommendation"]["status"] == "provisional"
    assert payload["recommendation"]["must_not_claim_global_optimum"] is True


def test_ablation_rejects_different_case_hashes():
    first = _run(3)
    second = _run(5)
    second.summary["metadata"]["case_hash"] = "different"

    try:
        build_topk_ablation([first, second])
    except ValueError as exc:
        assert "same" in str(exc)
    else:
        raise AssertionError("case hash mismatch must be rejected")
