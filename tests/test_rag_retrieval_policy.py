from __future__ import annotations

import pytest

from mcp.rag_retrieval_policy import (
    RagOnlineAlignmentConfig,
    RagRetrievalPolicy,
    RagRetrievalPolicyConfig,
    decompose_multi_evidence_query,
    dynamic_evidence_budget,
    facet_coverage_priorities,
    normalize_item,
    classify_answerability,
)


def _row(doc_id: str, chunk: int, content: str, score: float = 0.5, **metadata):
    meta = {"doc_id": doc_id, "chunk_index": chunk, "status": "active", **metadata}
    return {
        "doc_id": doc_id,
        "chunk": chunk,
        "content": content,
        "score": score,
        "metadata": meta,
    }


def test_policy_and_alignment_configuration_fail_fast():
    with pytest.raises(ValueError, match="candidate multiplier"):
        RagRetrievalPolicyConfig(candidate_multiplier=0)
    with pytest.raises(ValueError, match="RAG_ONLINE_ALIGNMENT_MODE"):
        RagOnlineAlignmentConfig(mode="unknown")


def test_normalize_item_uses_stable_content_digest_without_document_id():
    first = normalize_item({"content": "same content", "metadata": {}})
    second = normalize_item({"content": "same content", "metadata": {}})
    assert first["chunk_id"] == second["chunk_id"]
    assert first["chunk_id"].startswith("content:")


def test_policy_config_hash_changes_with_any_behavioral_threshold():
    baseline = RagRetrievalPolicyConfig()
    changed = RagRetrievalPolicyConfig(semantic_min_final_score=0.09)
    assert baseline.config_hash() != changed.config_hash()
    assert baseline.config_hash() == RagRetrievalPolicyConfig().config_hash()


def test_route_thresholds_can_be_calibrated_independently(monkeypatch):
    monkeypatch.setenv("RAG_POLICY_MIN_FINAL_SCORE", "0.08")
    monkeypatch.setenv("RAG_POLICY_EXACT_TERM_MIN_SCORE", "0.04")
    monkeypatch.setenv("RAG_POLICY_SEMANTIC_MIN_SCORE", "0.12")
    config = RagRetrievalPolicyConfig.from_env()
    assert config.thresholds_for_intent("exact_term")[0] == 0.04
    assert config.thresholds_for_intent("semantic")[0] == 0.12


def test_multi_evidence_query_decomposition_is_bounded_and_auditable():
    multi = decompose_multi_evidence_query("投标人需要同时满足哪些主体、人员和财务资格条件？")
    cross = decompose_multi_evidence_query("综合资格、地域、无效投标和例外条款，哪些条件共同决定投标是否可受理？")
    conflict = decompose_multi_evidence_query("该文件当前唯一状态是什么？")

    assert multi[0].startswith("投标人")
    assert {"主体资格条件", "人员资格条件", "财务资格条件"}.issubset(set(multi))
    assert {"资格条件", "地域", "无效投标", "例外条款"}.issubset(set(cross))
    assert conflict == ["该文件当前唯一状态是什么？", "正文状态", "附录状态"]
    assert decompose_multi_evidence_query("表格中的区域和基础金额分别是什么？") == [
        "表格中的区域和基础金额分别是什么？", "区域", "基础金额"
    ]
    assert decompose_multi_evidence_query("结合正文和表格，责任部门负责哪个区域？") == [
        "结合正文和表格，责任部门负责哪个区域？", "责任部门", "区域"
    ]


def test_dynamic_evidence_budget_tracks_facets_without_padding_to_top_k():
    assert dynamic_evidence_budget(["制度编号是什么？"], 5) == 1
    assert dynamic_evidence_budget(["分别是什么？", "区域", "基础金额"], 5) == 2
    assert dynamic_evidence_budget(["综合条件", "主体资格", "地域", "无效投标", "例外条款"], 5) == 5


def test_facet_coverage_prefers_fact_rows_over_section_headings():
    heading = _row("doc", 1, "第七章 无效投标情形（一）", 0.9)
    fact = _row("doc", 2, "签字无效情形：关键报价页缺少法定代表人签字", 0.7)

    priority_ids, items = facet_coverage_priorities(["无效投标"], [[heading, fact]])

    assert priority_ids == ["doc:2", "doc:1"]
    assert items["doc:2"]["facet_query"] == "无效投标"


def test_facet_coverage_expands_section_headings_to_adjacent_fact_chunks():
    first_heading = _row("doc", 10, "第七章 无效投标情形（一）", 0.9)
    second_heading = _row("doc", 20, "第八章 无效投标情形（二）", 0.8)
    first_fact = _row("doc", 11, "签字无效情形：关键报价页缺少法定代表人签字", 0.3)
    second_fact = _row("doc", 21, "保证金无效情形：投标保证金晚于截止时点到账", 0.3)

    priority_ids, items = facet_coverage_priorities(
        ["无效投标"],
        [[first_heading, second_heading]],
        hydrated_items=[first_heading, first_fact, second_heading, second_fact],
    )

    assert set(priority_ids) == {"doc:11", "doc:21"}


def test_facet_coverage_uses_structural_locator_when_chunk_ordinals_are_offset():
    heading = _row("doc", 22, "第三章 主体资格", 0.9, paragraph_index=24)
    fact = _row(
        "doc", 22, "主体资格：须为依法登记的独立法人", 0.3, paragraph_index=25
    )
    filler = _row("doc", 23, "章节背景说明 3-1", 0.3, paragraph_index=26)

    priority_ids, items = facet_coverage_priorities(
        ["主体资格条件"],
        [[heading]],
        hydrated_items=[heading, fact, filler],
    )

    assert priority_ids == ["doc:22"]
    assert items["doc:22"]["content"].startswith("主体资格：")
    assert items["doc:22"]["_facet_heading_neighbor"] is True


def test_answerability_conflict_uses_structured_metadata_not_refusal_wording():
    items = [
        _row("a", 0, "status is active", conflict_group="current-status", conflict_value="active"),
        _row("b", 0, "status is paused", conflict_group="current-status", conflict_value="paused"),
    ]
    assert classify_answerability(items) == ("conflict", "contradictory_scoped_evidence")


def test_answerability_detects_explicit_conflict_statement():
    items = [_row("a", 0, "说明：正文与附录状态冲突时，不得推断唯一状态。")]

    assert classify_answerability(items, query="该规则当前唯一状态是什么？") == (
        "conflict",
        "explicit_conflict_statement",
    )


def test_unrelated_conflict_note_does_not_poison_fact_answerability():
    items = [
        _row("a", 0, "制度编号：DF-2028-005"),
        _row("a", 1, "说明：正文与附录状态冲突时，不得推断唯一状态。"),
    ]

    assert classify_answerability(items, query="制度编号是什么？") == (
        "sufficient",
        "relevant_evidence_found",
    )


def test_answerability_detects_conflicting_component_status_rows():
    items = [
        _row("a", 0, "字段 (A9): 正文状态 | 值 (B9): 生效"),
        _row("a", 1, "字段 (A10): 附录状态 | 值 (B10): 暂停"),
    ]

    assert classify_answerability(items, query="该规则当前唯一状态是什么？") == (
        "conflict",
        "contradictory_component_statuses",
    )


@pytest.mark.asyncio
async def test_shared_policy_records_route_candidates_rerank_and_final_stages():
    calls = {"vector": [], "bm25": []}

    async def vector_search(query: str, top_k: int):
        calls["vector"].append((query, top_k))
        return [
            _row("semantic", 0, "API authentication overview", 0.9, rule_type="api"),
            _row("exact", 1, "API_KEY_HEADER must be sent in the header", 0.8, rule_type="api"),
        ]

    def bm25_search(query: str, top_k: int):
        calls["bm25"].append((query, top_k))
        return [
            _row("exact", 1, "API_KEY_HEADER must be sent in the header", 8.0, rule_type="api"),
            _row("lexical", 0, "API_KEY_HEADER compatibility notes", 4.0, rule_type="api"),
        ]

    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig(candidate_multiplier=4))
    results, trace = await policy.search(
        query="API_KEY_HEADER 怎么使用",
        top_k=3,
        vector_search=vector_search,
        bm25_search=bm25_search,
    )

    assert calls["bm25"] == [("API_KEY_HEADER 怎么使用", 12)]
    assert calls["vector"] == [("API_KEY_HEADER 怎么使用", 6)]
    assert results[0]["doc_id"] == "exact"
    assert len({item["chunk_id"] for item in results}) == len(results)
    assert trace["policy_version"] == "rse00-v2"
    assert trace["policy_config_hash"] == policy.config.config_hash()
    assert trace["candidate_k"] == 12
    assert trace["security_scope"] == "enforced_by_retrieval_callbacks_before_policy"
    assert trace["route"]["retrieval_mode"] == "lexical_heavy"
    assert [stage["name"] for stage in trace["stages"]] == [
        "lexical_candidates",
        "semantic_candidates",
        "query_overlap_rerank",
        "metadata_rerank",
        "business_rerank",
        "relevance_cutoff",
        "per_document_limit",
    ]
    assert all("content" not in item for stage in trace["stages"] for item in stage["items"])


@pytest.mark.asyncio
async def test_policy_respects_explicit_lexical_only_mode():
    async def vector_search(query: str, top_k: int):
        raise AssertionError("semantic callback must not run")

    def bm25_search(query: str, top_k: int):
        return [_row("lexical", 0, query, 1.0)]

    results, trace = await RagRetrievalPolicy().search(
        query="任意查询",
        top_k=2,
        vector_search=vector_search,
        bm25_search=bm25_search,
        requested_mode="lexical_only",
    )
    assert [item["doc_id"] for item in results] == ["lexical"]
    assert trace["selected_mode"] == "lexical_only"


@pytest.mark.asyncio
async def test_single_document_scope_can_return_more_than_cross_document_cap():
    rows = [_row("one-document", index, f"required evidence {index}", 0.9) for index in range(5)]

    async def vector_search(query: str, top_k: int):
        return rows[:top_k]

    def bm25_search(query: str, top_k: int):
        return rows[:top_k]

    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig(
        candidate_multiplier=2,
        max_per_document=2,
        dynamic_top_k=False,
        min_final_score=0.0,
        semantic_min_final_score=0.0,
        relative_score_floor=0.0,
        semantic_relative_score_floor=0.0,
    ))
    results, trace = await policy.search(
        query="required evidence",
        top_k=5,
        candidate_k=7,
        vector_search=vector_search,
        bm25_search=bm25_search,
        single_document_scope=True,
    )

    assert len(results) == 5
    assert trace["candidate_k"] == 7
    assert trace["effective_max_per_document"] == 5
    assert trace["single_document_scope"] is True


@pytest.mark.asyncio
async def test_single_document_dynamic_budget_stops_after_one_simple_fact():
    rows = [_row("one-document", index, f"制度编号：DF-{index}", 0.9) for index in range(5)]

    async def vector_search(query: str, top_k: int):
        return rows[:top_k]

    def bm25_search(query: str, top_k: int):
        return rows[:top_k]

    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig(
        min_final_score=0.0,
        semantic_min_final_score=0.0,
        relative_score_floor=0.0,
        semantic_relative_score_floor=0.0,
    ))
    results, trace = await policy.search(
        query="制度编号是什么？",
        top_k=5,
        candidate_k=20,
        vector_search=vector_search,
        bm25_search=bm25_search,
        single_document_scope=True,
    )

    assert len(results) == 1
    assert trace["effective_final_budget"] == 1


@pytest.mark.asyncio
async def test_policy_rejects_low_relevance_and_reports_no_evidence():
    async def vector_search(query: str, top_k: int):
        return [_row("noise", 0, "unrelated material", 0.01)]

    def bm25_search(query: str, top_k: int):
        return []

    policy = RagRetrievalPolicy(RagRetrievalPolicyConfig(semantic_min_final_score=0.2))
    results, trace = await policy.search(
        query="specific missing evidence",
        top_k=5,
        vector_search=vector_search,
        bm25_search=bm25_search,
    )

    assert results == []
    assert trace["evidence_available"] is False
    assert trace["termination_reason"] == "no_relevant_evidence"
    assert trace["excluded"][0]["reason"] == "below_relevance_cutoff"
