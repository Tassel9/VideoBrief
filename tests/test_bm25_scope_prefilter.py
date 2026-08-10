from mcp.bm25_index import BM25Index


def test_bm25_scope_filter_applies_before_ranking_and_score_normalization(tmp_path):
    index = BM25Index(str(tmp_path / "bm25"))
    index.build([
        {"content": "API_KEY_HEADER secret exact exact exact", "metadata": {"tenant_id": "tenant-b", "doc_id": "b"}},
        {"content": "API_KEY_HEADER allowed", "metadata": {"tenant_id": "tenant-a", "doc_id": "a"}},
    ])

    results = index.search(
        "API_KEY_HEADER",
        top_k=1,
        metadata_filter=lambda metadata: metadata.get("tenant_id") == "tenant-a",
    )

    assert [item["metadata"]["doc_id"] for item in results] == ["a"]
    assert results[0]["score"] == 1.0
