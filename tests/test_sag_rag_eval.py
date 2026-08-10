from __future__ import annotations

from pathlib import Path

import pytest

from mcp.sag_retrieval import SagScopeViolation
from scripts.run_sag_rag_eval import (
    ScopedEvalKnowledgeBase,
    _paired_macro_delta,
    _percentile,
    _write_comparison,
)


def _row() -> dict:
    return {
        "doc_id": "doc-a",
        "chunk": 0,
        "chunk_id": "doc-a:0",
        "content": "合同自签署之日起生效。",
        "title": "合同",
        "metadata": {"doc_id": "doc-a", "source_chunk_id": "doc-a:0"},
    }


def _report(*, recall: float, precision: float, p95: float, modes: dict | None = None) -> dict:
    return {
        "provenance": {
            "cases_sha256": "cases",
            "corpus_sha256": "corpus",
            "sag_embedding_model": "embedding",
            "sag_llm_model": "llm",
        },
        "metrics": {
            "recall_at_5": recall,
            "precision_at_5": precision,
            "context_recall_at_5": recall,
            "context_precision_at_5": precision,
            "hit_at_1": recall,
            "mrr_at_5": recall,
            "ndcg_at_5": recall,
            "p95_latency_ms": p95,
            "scope_leakage_count": 0,
            "stability_runs": 1,
            "retrieval_mode_dist": modes or {},
            "quality_gates": {
                "recall_at_5": True,
                "precision_at_5": True,
                "context_recall_at_5": True,
                "context_precision_at_5": True,
                "scope_partition_leakage": True,
                "stability_evidence": False,
            },
        },
    }


def test_percentile_uses_linear_interpolation() -> None:
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.50) == 2.5
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.95) == pytest.approx(3.85)


def test_sag_hydration_uses_canonical_text_and_scope() -> None:
    kb = ScopedEvalKnowledgeBase(
        lambda _query, _top_k: [],
        [_row()],
        tenant_id="tenant-a",
        user_id="user-a",
    )
    hydrated = kb.hydrate_sag_results(
        [{
            "source_chunk_id": "doc-a:0",
            "score": 0.91,
            "metadata": {
                "tenant_id": "tenant-a",
                "user_id": "user-a",
                "doc_id": "doc-a",
                "source_chunk_id": "doc-a:0",
                "retrieval_mode": "sag_vector",
            },
        }],
        tenant_id="tenant-a",
        user_id="user-a",
        allowed_doc_ids=["doc-a"],
    )
    assert hydrated[0]["content"] == "合同自签署之日起生效。"
    assert hydrated[0]["chunk_id"] == "doc-a:0"
    assert hydrated[0]["retrieval_mode"] == "sag_vector"


def test_sag_hydration_fails_closed_for_unknown_chunk() -> None:
    kb = ScopedEvalKnowledgeBase(
        lambda _query, _top_k: [],
        [_row()],
        tenant_id="tenant-a",
        user_id="user-a",
    )
    with pytest.raises(SagScopeViolation, match="unknown canonical chunk"):
        kb.hydrate_sag_results(
            [{
                "source_chunk_id": "foreign:0",
                "metadata": {
                    "tenant_id": "tenant-a",
                    "user_id": "user-a",
                    "doc_id": "doc-a",
                },
            }],
            tenant_id="tenant-a",
            user_id="user-a",
            allowed_doc_ids=["doc-a"],
        )


def test_macro_delta_is_attributed_against_policy_control() -> None:
    control = _report(recall=0.80, precision=0.20, p95=10.0)
    candidate = _report(recall=0.90, precision=0.30, p95=10.0)
    assert _paired_macro_delta(candidate, control) == pytest.approx(0.10)


def test_comparison_keeps_promotion_blocked_without_stability(tmp_path: Path) -> None:
    reports = {
        "current_control": _report(recall=0.80, precision=0.20, p95=10.0),
        "policy_control": _report(recall=0.82, precision=0.22, p95=10.0),
        "sag_vector": _report(
            recall=0.99,
            precision=0.40,
            p95=11.0,
            modes={"sag_vector": 10},
        ),
        "sag_multi": _report(
            recall=0.99,
            precision=0.40,
            p95=11.0,
            modes={"sag_multi": 10},
        ),
    }
    output = tmp_path / "comparison.md"
    decisions = _write_comparison(
        reports,
        output,
        scope_probes={"passed": True},
        index_summary={"doc_ids": ["doc-a"], "chunk_count": 1, "event_count": 1},
    )
    assert decisions["sag_vector"]["promotion_ready"] is False
    assert decisions["sag_multi"]["promotion_ready"] is False
    assert "生产模式继续保持 `disabled`" in output.read_text(encoding="utf-8")
