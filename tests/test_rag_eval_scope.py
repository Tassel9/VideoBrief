from __future__ import annotations

import pytest

from scripts.run_rag_quant_eval import _EvalBM25Adapter, _EvalKnowledgeBaseAdapter


def _rows():
    return [
        {"doc_id": "a", "metadata": {"doc_id": "a", "tenant_id": "tenant-a"}},
        {"doc_id": "b", "metadata": {"doc_id": "b", "tenant_id": "tenant-b"}},
    ]


@pytest.mark.asyncio
async def test_eval_vector_adapter_prefilters_tenant_before_top_k():
    adapter = _EvalKnowledgeBaseAdapter(lambda query, top_k: _rows())
    results = await adapter.search_with_scores("query", top_k=1, tenant_id="tenant-b")
    assert [item["doc_id"] for item in results] == ["b"]


def test_eval_bm25_adapter_prefilters_metadata_before_top_k():
    adapter = _EvalBM25Adapter(lambda query, top_k: _rows())
    results = adapter.search(
        "query",
        top_k=1,
        metadata_filter=lambda metadata: metadata.get("tenant_id") == "tenant-b",
    )
    assert [item["doc_id"] for item in results] == ["b"]
