from __future__ import annotations

from core.evo_reranker import EvoGroup, EvoSegment
from scripts.run_evo_rerank_eval import _case_metrics, _rank_variant


def _case():
    segments = [
        {"segment_id": "answer", "order": 0, "text": "current", "relevance_grade": 2},
        {"segment_id": "support-a", "order": 1, "text": "support", "relevance_grade": 1},
        {"segment_id": "support-b", "order": 2, "text": "support", "relevance_grade": 1},
        {"segment_id": "stale", "order": 3, "text": "old", "relevance_grade": 0},
    ]
    return {
        "groups": [{"segments": segments}],
        "answer_ids": ["answer"],
        "relevant_ids": ["answer", "support-a", "support-b"],
        "stale_ids": ["stale"],
        "expected_latest_id": "answer",
        "temporal_target": "latest",
    }


def test_v2_metrics_use_answer_ids_and_actual_returned_items():
    metrics = _case_metrics(_case(), ["answer", "support-a", "support-b"])

    assert metrics["hit_at_1"] == 1.0
    assert metrics["precision_at_returned"] == 1.0
    assert metrics["precision_at_3"] == 1.0
    assert metrics["stale_memory_suppression"] == 1.0
    assert metrics["ndcg_at_5"] == 1.0


def test_policy_only_ablation_does_not_consume_evo_semantic_scores():
    group = EvoGroup(
        "document:ticket",
        (
            EvoSegment("old", 0, "旧状态", {"status": "superseded", "fact_key": "ticket"}),
            EvoSegment("current", 1, "neutral", {"is_current": True, "fact_key": "ticket"}),
        ),
        ("old", "current"),
    )
    base = {"old": 0.95, "current": 0.5}
    evo = {"old": 0.99, "current": 0.1}

    ranking, trace = _rank_variant(
        "policy_only",
        "当前状态是什么？",
        [group],
        base,
        evo,
        0.8,
        0.65,
        return_budget=3,
    )

    assert ranking == ["current"]
    assert trace["evo_weight"] == 0.0


def test_semantic_ablation_uses_evo_but_not_temporal_suppression():
    group = EvoGroup(
        "document:ticket",
        (EvoSegment("old", 0, "old"), EvoSegment("current", 1, "current")),
        ("old", "current"),
    )
    ranking, trace = _rank_variant(
        "evo_semantic",
        "current status?",
        [group],
        {"old": 0.95, "current": 0.5},
        {"old": 0.1, "current": 0.9},
        0.8,
        0.65,
        return_budget=2,
    )

    assert ranking[0] == "current"
    assert trace["temporal_applied"] is False
