from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts.run_longmemeval_evo_eval import (
    MAX_REQUEST_TOKENS,
    MAX_SEGMENTS,
    MAX_TURN_CANDIDATES,
    _evo_model_query,
    _gold_turn_ids,
    _retrieval_metrics,
    _session_rows,
    _session_evo_scores,
    _turn_rows,
    build_turn_group,
    compact_turn,
    hybrid_candidates,
    turn_session_candidates,
    validate_answer_configuration,
)


def _args(**overrides):
    values = {
        "retrieval_only": False,
        "answer_url": "https://answer.test/v1",
        "answer_token": "a",
        "answer_model": "answer-model",
        "judge_url": "https://judge.test/v1",
        "judge_token": "j",
        "judge_model": "judge-model",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_answer_evaluation_is_fail_closed_and_requires_independent_judge():
    with pytest.raises(ValueError, match="requires explicit"):
        validate_answer_configuration(_args(judge_token=""))
    with pytest.raises(ValueError, match="must be distinct"):
        validate_answer_configuration(_args(
            judge_url="https://answer.test/v1", judge_model="answer-model"
        ))
    validate_answer_configuration(_args(retrieval_only=True, answer_url="", judge_url=""))


def test_longmemeval_sessions_preserve_ids_dates_and_turns():
    rows = _session_rows({
        "haystack_session_ids": ["s1"],
        "haystack_dates": ["2026-01-01"],
        "haystack_sessions": [[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world"},
        ]],
    })
    assert rows[0]["session_id"] == "s1"
    assert "2026-01-01" in rows[0]["text"]
    assert "user: hello" in rows[0]["text"]


def test_hybrid_first_stage_is_bounded_and_returns_score_map():
    sessions = [
        {"session_id": "s1", "date": "2026-01-01", "text": "alpha project"},
        {"session_id": "s2", "date": "2026-01-02", "text": "beta project"},
        {"session_id": "s3", "date": "2026-01-03", "text": "unrelated"},
    ]

    def embedding(texts):
        return [[1.0, 0.0] if "alpha" in text else [0.0, 1.0] for text in texts]

    selected, scores = hybrid_candidates(
        query="alpha", sessions=sessions, embedding_function=embedding, top_n=2
    )
    assert selected[0]["session_id"] == "s1"
    assert len(selected) == len(scores) == 2


def test_longmemeval_retrieval_metrics_use_evidence_session_ids():
    metrics = _retrieval_metrics(["evidence"], ["noise", "evidence"])
    assert metrics == {"recall_at_5": 1.0, "hit_at_1": 0.0, "mrr_at_5": 0.5}


def test_longmemeval_evo_query_includes_question_time_without_mutating_question():
    item = {
        "question": "What did I decide?",
        "question_date": "2026-02-03",
    }
    assert _evo_model_query(item) == (
        "Question time: 2026-02-03\nQuestion: What did I decide?"
    )


def test_turn_rows_pair_messages_preserve_chronology_and_isolate_labels():
    item = {
        "haystack_session_ids": ["late", "early"],
        "haystack_dates": ["2026-02-02", "2026-01-01"],
        "haystack_sessions": [
            [
                {"role": "user", "content": "late question"},
                {"role": "assistant", "content": "late answer"},
            ],
            [
                {"role": "user", "content": "first", "has_answer": True},
                {"role": "assistant", "content": "second"},
                {"role": "user", "content": "odd final message"},
            ],
        ],
    }

    rows = _turn_rows(item)

    assert [row["turn_id"] for row in rows] == [
        "early:turn:0", "early:turn:1", "late:turn:0",
    ]
    assert [row["global_order"] for row in rows] == [0, 1, 2]
    assert rows[1]["text"].endswith("User: odd final message")
    assert all("has_answer" not in row for row in rows)
    assert _gold_turn_ids(item) == ["early:turn:0"]


def test_compact_turn_keeps_head_tail_and_late_query_window():
    text = "HEAD-" + ("a" * 1200) + ("b" * 900) + "rare-nebula-answer" + ("c" * 1200) + "-TAIL"

    compacted = compact_turn(text, "rare nebula answer")

    assert len(compacted) <= 2048
    assert compacted.startswith("HEAD-")
    assert "rare-nebula-answer" in compacted
    assert compacted.endswith("-TAIL")


def test_turn_candidate_selection_uses_session_max_and_adds_second_turn_for_top_12():
    item = {
        "haystack_session_ids": [f"s{index}" for index in range(21)],
        "haystack_dates": [f"2026-01-{index + 1:02d}" for index in range(21)],
        "haystack_sessions": [
            [
                {"role": "user", "content": "needle" if index == 0 else f"noise {index}"},
                {"role": "assistant", "content": "support"},
                {"role": "user", "content": f"second {index}"},
                {"role": "assistant", "content": "context"},
            ]
            for index in range(21)
        ],
    }
    turns = _turn_rows(item)

    def embedding(texts):
        return [[1.0, 0.0] if "needle" in text else [0.0, 1.0] for text in texts]

    selected = turn_session_candidates(
        query="needle", turns=turns, embedding_function=embedding, session_top_n=20
    )

    assert selected["selected_sessions"][0] == "s0"
    assert len(selected["selected_sessions"]) == 20
    assert len(selected["candidate_turn_ids"]) == MAX_TURN_CANDIDATES
    assert selected["session_scores"]["s0"] == max(
        selected["turn_scores"]["s0:turn:0"],
        selected["turn_scores"]["s0:turn:1"],
    )


def test_turn_payload_respects_segment_candidate_and_token_budgets():
    item = {
        "haystack_session_ids": [f"s{index}" for index in range(20)],
        "haystack_dates": [f"2026-01-{index + 1:02d}" for index in range(20)],
        "haystack_sessions": [
            [
                {"role": "user", "content": f"candidate {index} " + ("long text " * 600)},
                {"role": "assistant", "content": "answer " + ("detail " * 600)},
                {"role": "user", "content": "adjacent " + ("context " * 500)},
                {"role": "assistant", "content": "more context"},
            ]
            for index in range(20)
        ],
    }
    turns = _turn_rows(item)
    candidate_ids = [row["turn_id"] for row in turns[:MAX_TURN_CANDIDATES]]

    group, stats = build_turn_group(
        case_id="budget", query="candidate detail", turns=turns,
        candidate_turn_ids=candidate_ids,
    )

    assert len(group.candidate_ids) <= MAX_TURN_CANDIDATES
    assert len(group.segments) <= MAX_SEGMENTS
    assert set(group.candidate_ids).issubset({segment.segment_id for segment in group.segments})
    assert stats["payload_tokens"] <= MAX_REQUEST_TOKENS
    assert stats["payload_truncated"] is True


def test_turn_payload_expands_neighbors_outward_in_round_robin_order():
    item = {
        "haystack_session_ids": ["s1"],
        "haystack_dates": ["2026-01-01"],
        "haystack_sessions": [[
            value
            for index in range(12)
            for value in (
                {"role": "user", "content": f"question {index}"},
                {"role": "assistant", "content": f"answer {index}"},
            )
        ]],
    }
    turns = _turn_rows(item)

    group, _ = build_turn_group(
        case_id="outward", query="answer 6", turns=turns,
        candidate_turn_ids=["s1:turn:6"],
    )

    payload_ids = {segment.segment_id for segment in group.segments}
    assert {"s1:turn:5", "s1:turn:7", "s1:turn:4", "s1:turn:8"}.issubset(payload_ids)
    assert len(payload_ids) > 3


def test_turn_scores_aggregate_to_session_max_without_gold_inputs():
    turns = [
        {"turn_id": "s1:turn:0", "session_id": "s1"},
        {"turn_id": "s1:turn:1", "session_id": "s1"},
        {"turn_id": "s2:turn:0", "session_id": "s2"},
    ]
    assert _session_evo_scores(
        {"s1:turn:0": 0.2, "s1:turn:1": 0.9, "s2:turn:0": 0.4},
        turns,
        ["s1", "s2"],
    ) == {"s1": 0.9, "s2": 0.4}
