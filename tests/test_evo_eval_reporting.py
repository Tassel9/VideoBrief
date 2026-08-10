from __future__ import annotations

from evaluation.evo_release_reporting import GATES, render_markdown, select_candidate
from evaluation.evo_parameter_selection import select_parameters
from scripts.build_evo_dev_dataset import build_cases
from services.evo_reranker.model_selection import select_model
from scripts.prepare_longmemeval import validate_rows


def _passing_metrics(quality_macro: float):
    values = {
        "recall_at_5": 0.985,
        "precision_at_5": 0.40,
        "context_precision_at_5": 0.45,
        "precision_at_returned": 0.70,
        "context_precision_at_returned": 0.70,
        "refusal_accuracy": 0.95,
        "paired_macro_delta": 0.03,
        "paired_bootstrap_ci_low": 0.01,
        "memory_precision_at_3": 0.75,
        "latest_state_accuracy": 0.90,
        "stale_memory_suppression": 0.95,
        "stale_memory_error_reduction": 0.50,
        "order_gain": 0.12,
        "longmemeval_relative_gain": 0.06,
        "evo_service_p95_ms": 2500,
        "e2e_p95_growth": 0.15,
        "cost_growth": 0.15,
        "top5_jaccard": 0.97,
        "scope_partition_leakage": 0,
        "quality_macro": quality_macro,
    }
    assert {gate.key for gate in GATES}.issubset(values)
    return values


def _payload(small_quality=0.80, large_quality=0.81):
    return {
        "status": "evaluation_complete",
        "real_query_freeze_status": "frozen",
        "control": {"metrics": {"recall_at_5": 0.99}},
        "candidates": {
            "0.8B": {"metrics": _passing_metrics(small_quality)},
            "4B": {"metrics": _passing_metrics(large_quality)},
        },
        "release_signatures": {
            "independent_judge": False,
            "human_review": False,
            "release_ledger": False,
        },
    }


def test_dev_dataset_has_exact_frozen_shape_and_is_not_release_eligible():
    cases = build_cases()
    assert len(cases) == 120
    assert {case["split"] for case in cases} == {"development"}
    assert {case["synthetic"] for case in cases} == {True}
    assert len({case["case_id"] for case in cases}) == 120
    assert {case["category"] for case in cases} == {
        "document_coreference", "version_conflict", "temporal_update", "agent_memory"
    }


def test_gpu_memory_selector_uses_4b_only_at_or_above_24gb():
    assert select_model(24575).model_tier == "0.8B"
    selected = select_model(24576)
    assert selected.model_tier == "4B"
    assert "EVO_MODEL_REVISION=ca0c934" in selected.compose_env()


def test_longmemeval_validator_keeps_abstention_out_of_retrieval_count():
    rows = []
    for index in range(3):
        rows.append({
            "question_id": f"q{index}_abs" if index == 2 else f"q{index}",
            "question_type": "knowledge-update",
            "question": "q",
            "answer": "a",
            "haystack_session_ids": ["s"],
            "haystack_dates": ["2026-01-01"],
            "haystack_sessions": [[{"role": "user", "content": "x"}]],
            "answer_session_ids": [] if index == 2 else ["s"],
        })
    assert validate_rows(rows, expected_count=3) == (3, 2)


def test_parameter_selection_prefers_small_model_below_two_point_gain():
    def report(model_id, quality, document_weight=0.65):
        return {
            "development_only": True,
            "model": {"model_id": model_id, "model_revision": "locked"},
            "parameters": {"document_weight": document_weight, "memory_weight": 0.6},
            "control": {"recall_at_5": 0.99},
            "candidate": {"recall_at_5": 0.99},
            "macro_average": {"candidate": quality},
            "client_latency_ms": {"p95": 2000},
            "top5_jaccard": 0.97,
            "fallback_count": 0,
            "dataset_sha256": "dataset",
            "code_version": "code",
        }

    result = select_parameters([
        report("MiG-NJU/EvoEmbedding-0.8B", 0.80),
        report("MiG-NJU/EvoEmbedding-4B", 0.819),
    ])
    assert result["selected_tier"] == "0.8B"
    result = select_parameters([
        report("MiG-NJU/EvoEmbedding-0.8B", 0.80),
        report("MiG-NJU/EvoEmbedding-4B", 0.82),
    ])
    assert result["selected_tier"] == "4B"


def test_smaller_model_wins_tie_and_4b_requires_two_point_quality_gain():
    selected, _ = select_candidate(_payload(small_quality=0.80, large_quality=0.819))
    assert selected == "0.8B"
    selected, _ = select_candidate(_payload(small_quality=0.80, large_quality=0.82))
    assert selected == "4B"


def test_missing_metric_blocks_candidate_and_highlight_requires_all_signatures():
    payload = _payload()
    del payload["candidates"]["0.8B"]["metrics"]["order_gain"]
    del payload["candidates"]["4B"]["metrics"]["order_gain"]
    selected, _ = select_candidate(payload)
    assert selected == "blocked"
    assert "未生成" in render_markdown(payload)

    signed = _payload()
    signed["status"] = "production_enabled"
    signed["release_signatures"] = {
        "independent_judge": True,
        "human_review": True,
        "release_ledger": True,
    }
    report = render_markdown(signed)
    assert "将 Precision@5 从 24.2% 提升至 40.0%" in report
    assert "X/Y/Z" not in report
