import json
from types import SimpleNamespace

import httpx
import pytest

from core.evo_reranker import (
    EVO_SCHEMA_VERSION,
    EvoDocumentReranker,
    EvoGroup,
    EvoMemoryReranker,
    EvoRerankConfig,
    EvoRerankerClient,
    EvoSegment,
    build_document_groups,
    build_memory_groups,
    effective_evo_weight,
    fuse_evo_scores,
    is_current_state_query,
    select_fused_candidate_ids,
    should_rerank_document,
    temporal_query_mode,
)
from memory.agent_memory import AgentMemoryStore
from memory.scope_policy import MemoryScopeRequest


def _config(surface="document", mode="enforce", **overrides):
    values = {
        "surface": surface,
        "mode": mode,
        "base_url": "https://evo.internal",
        "token": "secret",
        "timeout_seconds": 1.0,
        "max_total_tokens": 200,
    }
    values.update(overrides)
    return EvoRerankConfig(**values)


def _doc(chunk, content, *, doc_id="d1", sheet_name="", fact_key=""):
    return {
        "chunk_id": f"{doc_id}:{chunk}",
        "doc_id": doc_id,
        "chunk": chunk,
        "content": content,
        "metadata": {
            "doc_id": doc_id,
            "chunk_index": chunk,
            "sheet_name": sheet_name,
            **({"fact_key": fact_key} if fact_key else {}),
        },
        "_evo_base_relevance": 0.5,
    }


def _success_transport(score_by_id):
    def handler(request):
        body = json.loads(request.content.decode("utf-8"))
        rows = []
        for group in body["groups"]:
            ranked = sorted(group["candidate_ids"], key=lambda value: score_by_id[value], reverse=True)
            for rank, segment_id in enumerate(ranked, start=1):
                rows.append({
                    "segment_id": segment_id,
                    "cosine_score": score_by_id[segment_id],
                    "evo_rank": rank,
                })
        return httpx.Response(200, json={
            "schema_version": EVO_SCHEMA_VERSION,
            "model_id": "test-evo",
            "model_revision": "revision-1",
            "model_sha256": "abc",
            "upstream_revision": "upstream-1",
            "duration_ms": 12.5,
            "truncated": False,
            "results": rows,
        })
    return httpx.MockTransport(handler)


def test_document_groups_restore_order_include_candidates_and_separate_sheets():
    candidates = [
        _doc(3, "third", sheet_name="A"),
        _doc(1, "first", sheet_name="A"),
        _doc(2, "sheet b", sheet_name="B"),
    ]
    context = [_doc(0, "start", sheet_name="A"), _doc(2, "middle", sheet_name="A")]
    groups = build_document_groups(candidates, context, _config(max_total_tokens=100), query="find")

    assert len(groups) == 2
    assert [segment.segment_id for segment in groups[0].segments] == ["d1:0", "d1:1", "d1:2", "d1:3"]
    assert groups[0].candidate_ids == ("d1:3", "d1:1")
    assert groups[1].candidate_ids == ("d1:2",)


def test_document_groups_drop_unordered_stream_instead_of_inventing_order():
    candidates = [
        {"chunk_id": "a", "doc_id": "d", "content": "one", "metadata": {"doc_id": "d"}},
        {"chunk_id": "b", "doc_id": "d", "content": "two", "metadata": {"doc_id": "d"}},
    ]
    assert build_document_groups(candidates, [], _config(), query="q") == []


def test_document_groups_keep_candidates_under_tight_budget():
    candidates = [_doc(index, "中" * 100) for index in range(3)]
    groups = build_document_groups(
        candidates,
        [_doc(9, "context" * 100)],
        _config(max_total_tokens=30),
        query="查询",
    )
    assert set(groups[0].candidate_ids) == {"d1:0", "d1:1", "d1:2"}
    assert sum(len(segment.text) for segment in groups[0].segments) <= 30


def test_exact_term_bypasses_unless_temporal_or_conflict_signal_present():
    candidates = [_doc(0, "a"), _doc(1, "b")]
    assert should_rerank_document("exact_term", "API_KEY_HEADER", candidates)[0] is False
    assert should_rerank_document("exact_term", "API_KEY_HEADER 最新版本", candidates)[0] is True
    assert should_rerank_document("exact_term", "该政策的最终审批时限", candidates)[0] is False
    assert should_rerank_document("semantic", "风险", candidates)[0] is True


def test_current_state_query_is_explicit_and_chinese_terms_are_not_mojibake():
    assert is_current_state_query("工单的最新状态是什么？") is True
    assert is_current_state_query("用户当前确认的偏好是什么？") is True
    assert is_current_state_query("该政策的最终审批时限是多少？") is False
    assert temporal_query_mode("2025年3月1日当时的状态是什么？") == "historical"
    assert temporal_query_mode("截至目前的状态是什么？") == "latest"


def test_profile_weight_separates_semantic_and_temporal_queries():
    config = _config(weight=0.5, semantic_weight=0.65, temporal_evo_weight=0.5)
    assert effective_evo_weight(config, "跨段指代答案是什么？") == 0.65
    assert effective_evo_weight(config, "当前状态是什么？") == 0.5


def test_protected_top_k_blocks_semantic_outsider_and_records_admission_trace():
    trace = {"fused_scores": [
        {"segment_id": "a", "temporal_role": None},
        {"segment_id": "b", "temporal_role": None},
        {"segment_id": "c", "temporal_role": None},
    ]}

    selected = select_fused_candidate_ids(
        ["c", "b", "a"],
        trace,
        return_budget=2,
        control_ids=["a", "b", "c"],
        admission_policy="protected_top_k",
    )

    assert selected == ["b", "a"]
    assert trace["protected_ids"] == ["a", "b"]
    assert trace["admitted_ids"] == ["b", "a"]
    assert trace["backfilled_ids"] == []
    assert trace["admission_reason"] == "semantic_protected_pool"


def test_protected_top_k_temporal_suppression_backfills_in_base_order():
    trace = {"fused_scores": [
        {"segment_id": "old", "temporal_role": "superseded"},
        {"segment_id": "support", "temporal_role": "support"},
        {"segment_id": "current", "temporal_role": "current_authority"},
        {"segment_id": "later", "temporal_role": None},
    ]}

    selected = select_fused_candidate_ids(
        ["current", "old", "support", "later"],
        trace,
        return_budget=2,
        control_ids=["old", "support", "current", "later"],
        admission_policy="protected_top_k",
    )

    assert selected == ["support", "current"]
    assert trace["backfilled_ids"] == ["current"]
    assert trace["admission_reason"] == "temporal_authority_backfill"


def test_subject_safe_temporal_policy_does_not_cross_ticket_keys():
    groups = [EvoGroup(
        "document:mixed-ticket-stream",
        (
            EvoSegment("a-old", 0, "Ticket T-100 status is processing.", {"ticket_id": "T-100"}),
            EvoSegment("b-old", 1, "Ticket T-200 status is waiting.", {"ticket_id": "T-200"}),
            EvoSegment("a-current", 2, "Ticket T-100 current status is closed.", {"ticket_id": "T-100"}),
            EvoSegment("b-note", 3, "Ticket T-200 owner is Robin.", {"ticket_id": "T-200"}),
        ),
        ("a-old", "b-old", "a-current", "b-note"),
    )]

    _, trace = fuse_evo_scores(
        query="What is the latest status of ticket T-100?",
        groups=groups,
        base_scores={"a-old": 0.9, "b-old": 0.8, "a-current": 0.7, "b-note": 0.6},
        evo_scores={"a-old": 0.8, "b-old": 0.7, "a-current": 0.9, "b-note": 0.6},
        evo_weight=0.5,
        temporal_weight=0.65,
    )

    rows = {row["segment_id"]: row for row in trace["fused_scores"]}
    assert rows["a-old"]["temporal_role"] == "superseded"
    assert rows["a-current"]["temporal_role"] == "current_authority"
    assert rows["b-old"]["temporal_role"] is None
    assert rows["b-note"]["temporal_role"] is None
    assert rows["a-current"]["authority_key_hash"]


def test_implicit_authority_anchor_must_be_a_state_assertion():
    groups = [EvoGroup(
        "document:no-state-anchor",
        (
            EvoSegment("old", 0, "Ticket T-1 status is processing.", {"ticket_id": "T-1"}),
            EvoSegment("last", 1, "Ticket T-1 owner is Alex.", {"ticket_id": "T-1"}),
        ),
        ("old", "last"),
    )]

    _, trace = fuse_evo_scores(
        query="What is the latest ticket status?",
        groups=groups,
        base_scores={"old": 0.8, "last": 0.7},
        evo_scores={"old": 0.7, "last": 0.95},
        evo_weight=0.5,
        temporal_weight=0.65,
    )

    assert trace["temporal_applied"] is False
    assert all(row["temporal_role"] is None for row in trace["fused_scores"])


def test_fusion_calibrates_score_families_before_combining_them():
    groups = [EvoGroup(
        stream_id="document:d",
        segments=(
            EvoSegment("a", 0, "unrelated"),
            EvoSegment("b", 1, "answer"),
            EvoSegment("c", 2, "other"),
        ),
        candidate_ids=("a", "b", "c"),
    )]
    scores, trace = fuse_evo_scores(
        query="semantic answer",
        groups=groups,
        base_scores={"a": 0.92, "b": 0.70, "c": 0.60},
        evo_scores={"a": 0.71, "b": 0.90, "c": 0.68},
        evo_weight=0.50,
        temporal_weight=0.65,
    )

    assert scores["b"] > scores["a"]
    assert trace["score_calibration"] == "candidate_minmax"
    assert trace["temporal_applied"] is False


def test_temporal_fusion_suppresses_invalid_state_and_uses_sequence_order():
    groups = [EvoGroup(
        stream_id="document:version",
        segments=(
            EvoSegment("old", 1, "旧版要求请求超时为30秒。", {"fact_key": "request_timeout"}),
            EvoSegment("draft", 2, "评审草案建议调整，但尚未生效。", {"fact_key": "request_timeout"}),
            EvoSegment("current", 4, "当前生效版本将请求超时调整为5秒。", {"fact_key": "request_timeout"}),
            EvoSegment("after", 5, "监控面板已同步新配置。", {"fact_key": "request_timeout"}),
        ),
        candidate_ids=("old", "draft", "current", "after"),
    )]
    scores, trace = fuse_evo_scores(
        query="当前生效版本的请求超时是多少？",
        groups=groups,
        base_scores={"old": 0.94, "draft": 0.88, "current": 0.66, "after": 0.64},
        evo_scores={"old": 0.80, "draft": 0.72, "current": 0.79, "after": 0.68},
        evo_weight=0.50,
        temporal_weight=0.65,
    )

    assert max(scores, key=scores.get) == "current"
    fused = {row["segment_id"]: row for row in trace["fused_scores"]}
    assert fused["old"]["temporal_score"] == 0.0
    assert fused["draft"]["temporal_score"] == 0.0
    assert trace["temporal_applied"] is True


def test_temporal_authority_suppresses_semantically_strong_earlier_state():
    groups = [EvoGroup(
        stream_id="document:ticket",
        segments=(
            EvoSegment("created", 0, "工单创建。", {"ticket_id": "T-1"}),
            EvoSegment("processing", 1, "工单状态更新为处理中。", {"ticket_id": "T-1"}),
            EvoSegment("support", 2, "依赖服务已恢复。", {"ticket_id": "T-1"}),
            EvoSegment("current", 3, "工单当前状态为已关闭。", {"ticket_id": "T-1"}),
        ),
        candidate_ids=("created", "processing", "support", "current"),
    )]
    scores, trace = fuse_evo_scores(
        query="工单最新状态是什么？",
        groups=groups,
        base_scores={"created": 0.7, "processing": 0.95, "support": 0.8, "current": 0.6},
        evo_scores={"created": 0.7, "processing": 0.95, "support": 0.75, "current": 0.65},
        evo_weight=0.5,
        temporal_weight=0.65,
    )
    ranked = sorted(scores, key=scores.get, reverse=True)
    selected = select_fused_candidate_ids(ranked, trace, return_budget=3)
    rows = {row["segment_id"]: row for row in trace["fused_scores"]}

    assert rows["processing"]["temporal_role"] == "superseded"
    assert rows["current"]["temporal_role"] == "current_authority"
    assert "processing" not in selected
    assert selected[0] == "current"


def test_metadata_authority_precedes_text_and_streams_are_isolated():
    groups = [
        EvoGroup(
            "memory:user-a",
            (
                EvoSegment("a-old", 0, "current wording", {"status": "superseded", "preference_key": "theme"}),
                EvoSegment("a-current", 1, "neutral wording", {"is_current": True, "preference_key": "theme"}),
            ),
            ("a-old", "a-current"),
        ),
        EvoGroup(
            "memory:user-b",
            (EvoSegment("b-only", 0, "unrelated"),),
            ("b-only",),
        ),
    ]
    _, trace = fuse_evo_scores(
        query="当前偏好是什么？",
        groups=groups,
        base_scores={"a-old": 0.9, "a-current": 0.5, "b-only": 0.8},
        evo_scores={"a-old": 0.9, "a-current": 0.6, "b-only": 0.8},
        evo_weight=0.5,
        temporal_weight=0.65,
    )
    rows = {row["segment_id"]: row for row in trace["fused_scores"]}
    assert rows["a-old"]["temporal_role"] == "superseded"
    assert rows["a-current"]["temporal_role"] == "current_authority"
    assert rows["b-only"]["temporal_role"] is None


def test_historical_query_and_missing_anchor_fall_back_to_semantic_fusion():
    groups = [EvoGroup(
        "document:history",
        (EvoSegment("a", 0, "状态 A"), EvoSegment("b", 1, "状态 B")),
        ("a", "b"),
    )]
    for query in ("2025年1月1日当时是什么状态？", "目前状态如何？"):
        _, trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores={"a": 0.8, "b": 0.7},
            evo_scores={"a": 0.8, "b": 0.7},
            evo_weight=0.5,
            temporal_weight=0.65,
        )
        assert trace["temporal_applied"] is False


def test_as_of_query_selects_dated_anchor_and_excludes_undated_current_state():
    groups = [EvoGroup(
        "document:history",
        (
            EvoSegment("historical", 0, "2025-03-05：当时状态为等待审批。", {"fact_key": "deployment"}),
            EvoSegment("future", 1, "2025-04-01：审批通过。", {"fact_key": "deployment"}),
            EvoSegment("current", 2, "当前状态为已上线。", {"is_current": True, "fact_key": "deployment"}),
        ),
        ("historical", "future", "current"),
    )]
    scores, trace = fuse_evo_scores(
        query="截至 2025-03-05，当时是什么状态？",
        groups=groups,
        base_scores={"historical": 0.5, "future": 0.8, "current": 0.95},
        evo_scores={"historical": 0.8, "future": 0.7, "current": 0.9},
        evo_weight=0.65,
        temporal_weight=0.65,
    )
    ranking = select_fused_candidate_ids(sorted(scores, key=scores.get, reverse=True), trace)
    roles = {row["segment_id"]: row["temporal_role"] for row in trace["fused_scores"]}
    assert ranking == ["historical"]
    assert roles == {
        "historical": "historical_authority",
        "future": "out_of_time",
        "current": "out_of_time",
    }


def test_numeric_coreference_prefers_specific_answer_and_penalizes_non_applicable_stream():
    groups = [
        EvoGroup(
            "document:main",
            (
                EvoSegment("support", 0, "高风险变更先完成安全评审。"),
                EvoSegment("answer", 1, "完成上述步骤后，批准窗口为3个工作日。"),
            ),
            ("support", "answer"),
        ),
        EvoGroup(
            "document:legacy",
            (
                EvoSegment("distractor", 0, "普通变更为10个工作日。"),
                EvoSegment("exclusion", 1, "该说明不适用于高风险变更。"),
            ),
            ("distractor", "exclusion"),
        ),
    ]
    scores, trace = fuse_evo_scores(
        query="高风险变更的批准窗口多长？",
        groups=groups,
        base_scores={"support": 0.8, "answer": 0.6, "distractor": 0.95, "exclusion": 0.7},
        evo_scores={"support": 0.9, "answer": 0.7, "distractor": 0.75, "exclusion": 0.72},
        evo_weight=0.65,
        temporal_weight=0.65,
    )
    rows = {row["segment_id"]: row for row in trace["fused_scores"]}
    assert max(scores, key=scores.get) == "answer"
    assert rows["answer"]["answer_specificity"] == 1.0
    assert rows["distractor"]["group_scope_penalty"] == 0.15


def test_document_and_memory_modes_are_independent(monkeypatch):
    monkeypatch.setenv("EVO_DOCUMENT_MODE", "shadow")
    monkeypatch.setenv("EVO_MEMORY_MODE", "disabled")
    monkeypatch.setenv("EVO_RERANK_URL", "https://evo.internal")
    assert EvoRerankConfig.from_env("document").mode == "shadow"
    assert EvoRerankConfig.from_env("agent_memory").mode == "disabled"


@pytest.mark.asyncio
async def test_client_returns_only_scores_and_body_free_trace():
    config = _config()
    groups = build_document_groups([_doc(0, "secret body"), _doc(1, "other")], [], config, query="secret query")
    client = EvoRerankerClient(config, transport=_success_transport({"d1:0": 0.1, "d1:1": 0.8}))

    outcome = await client.rerank("secret query", groups)

    assert outcome.scores["d1:1"] == 0.9
    serialized = json.dumps(outcome.trace)
    assert "secret body" not in serialized
    assert "secret query" not in serialized
    assert outcome.trace["model_revision"] == "revision-1"


@pytest.mark.asyncio
async def test_client_opens_circuit_and_never_retries_online_request():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={"detail": "unavailable"})

    config = _config(failure_threshold=2, circuit_open_seconds=60)
    groups = build_document_groups([_doc(0, "a"), _doc(1, "b")], [], config, query="q")
    client = EvoRerankerClient(config, transport=httpx.MockTransport(handler))

    first = await client.rerank("q", groups)
    second = await client.rerank("q", groups)
    third = await client.rerank("q", groups)

    assert first.failed and second.failed and third.failed
    assert third.trace["failure_type"] == "circuit_open"
    assert calls == 2


@pytest.mark.asyncio
async def test_document_shadow_records_diff_but_preserves_control_order():
    items = [_doc(0, "old", fact_key="version"), _doc(1, "latest", fact_key="version")]
    reranker = EvoDocumentReranker(
        _config(mode="shadow"),
        transport=_success_transport({"d1:0": -0.5, "d1:1": 0.9}),
    )

    result, trace = await reranker.rerank(query="latest", intent="semantic", candidates=items)

    assert [row["chunk_id"] for row in result] == ["d1:0", "d1:1"]
    assert trace["treatment_ids"] == ["d1:1"]
    assert trace["candidate_scores"][0]["segment_id"] in {"d1:0", "d1:1"}


@pytest.mark.asyncio
async def test_document_enforce_applies_fused_order():
    items = [_doc(0, "old", fact_key="version"), _doc(1, "latest", fact_key="version")]
    reranker = EvoDocumentReranker(
        _config(mode="enforce", weight=0.8),
        transport=_success_transport({"d1:0": -0.5, "d1:1": 0.9}),
    )

    result, _ = await reranker.rerank(query="latest", intent="semantic", candidates=items)

    assert [row["chunk_id"] for row in result] == ["d1:1"]
    assert result[0]["evo_temporal_role"] == "current_authority"


@pytest.mark.asyncio
async def test_document_failure_preserves_control_order():
    items = [_doc(0, "old"), _doc(1, "latest")]
    reranker = EvoDocumentReranker(
        _config(mode="enforce"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(503)),
    )
    result, trace = await reranker.rerank(query="latest", intent="semantic", candidates=items)
    assert [row["chunk_id"] for row in result] == ["d1:0", "d1:1"]
    assert trace["status"] == "fallback"


def test_memory_groups_never_mix_users_or_visibility_streams():
    items = [
        {"memory_id": "m1", "tenant_id": "t", "user_id": "u1", "visibility_scope": "user", "created_at": "2026-01-01", "content": "one"},
        {"memory_id": "m2", "tenant_id": "t", "user_id": "u2", "visibility_scope": "user", "created_at": "2026-01-02", "content": "two"},
        {"memory_id": "m3", "tenant_id": "t", "user_id": "u1", "visibility_scope": "conversation", "source_conv_id": "c", "created_at": "2026-01-03", "content": "three"},
    ]
    groups = build_memory_groups(items, _config(surface="agent_memory", max_groups=4), query="q")
    assert len(groups) == 3
    assert all(len(group.candidate_ids) == 1 for group in groups)


@pytest.mark.asyncio
async def test_memory_enforce_keeps_policy_signal_and_adds_evo_signal():
    items = [
        {"memory_id": "m1", "tenant_id": "t", "user_id": "u", "visibility_scope": "user", "created_at": "2026-01-01", "content": "old", "rank_score": 0.9},
        {"memory_id": "m2", "tenant_id": "t", "user_id": "u", "visibility_scope": "user", "created_at": "2026-01-02", "content": "new", "rank_score": 0.8},
    ]
    reranker = EvoMemoryReranker(
        _config(surface="agent_memory", mode="enforce", weight=0.8),
        transport=_success_transport({"m1": -0.5, "m2": 0.9}),
    )
    result, trace = await reranker.rerank(query="new", items=items)
    assert [row["memory_id"] for row in result] == ["m2", "m1"]
    assert trace["changed"] is True


@pytest.mark.asyncio
async def test_memory_shadow_computes_diff_without_changing_order():
    items = [
        {"memory_id": "m1", "tenant_id": "t", "user_id": "u", "visibility_scope": "user", "created_at": "2026-01-01", "content": "old", "rank_score": 0.9},
        {"memory_id": "m2", "tenant_id": "t", "user_id": "u", "visibility_scope": "user", "created_at": "2026-01-02", "content": "new", "rank_score": 0.8},
    ]
    reranker = EvoMemoryReranker(
        _config(surface="agent_memory", mode="shadow", weight=0.8),
        transport=_success_transport({"m1": -0.5, "m2": 0.9}),
    )
    result, trace = await reranker.rerank(query="new", items=items)
    assert [row["memory_id"] for row in result] == ["m1", "m2"]
    assert trace["treatment_ids"] == ["m2", "m1"]


@pytest.mark.asyncio
async def test_memory_scope_filter_runs_before_evo_body_assembly(monkeypatch):
    class Collection:
        def query(self, **_kwargs):
            common = {
                "user_id": "u",
                "visibility_scope": "user",
                "memory_type": "agent_output",
                "source_type": "agent_conclusion",
                "created_at": "2026-01-01T00:00:00",
                "expires_at": "",
                "verified_level": "evidence_bound",
                "source_priority": 1,
            }
            return {
                "ids": [["allowed", "forbidden"]],
                "documents": [["allowed body", "cross tenant secret body"]],
                "metadatas": [[
                    {**common, "memory_id": "allowed", "tenant_id": "t1"},
                    {**common, "memory_id": "forbidden", "tenant_id": "t2"},
                ]],
                "distances": [[0.1, 0.05]],
            }

    class CapturingReranker:
        config = SimpleNamespace(mode="shadow")

        def __init__(self):
            self.items = []

        async def rerank(self, *, query, items):
            self.items = list(items)
            return list(items), {"status": "ok", "candidate_scores": []}

    monkeypatch.setenv("MEMORY_USER_SCOPE_MAX_ITEMS", "3")
    store = AgentMemoryStore(collection=Collection())
    capturing = CapturingReranker()
    store._evo_memory_reranker = capturing
    await store.search_by_policy_async(
        query="preference",
        top_k=3,
        scope_request=MemoryScopeRequest(user_id="u", tenant_id="t1", conv_id="c"),
    )

    assert [row["memory_id"] for row in capturing.items] == ["allowed"]
    assert all("cross tenant secret body" not in row["content"] for row in capturing.items)
