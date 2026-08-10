from __future__ import annotations

from collections import Counter

from scripts.build_evo_eval_v3_dataset import (
    CASES_PER_CATEGORY,
    CATEGORIES,
    SCHEMA_VERSION,
    build_split,
)


def test_v3_splits_are_independent_balanced_and_frozen_validation_is_ineligible():
    calibration = build_split("calibration")
    validation = build_split("validation")

    assert len(calibration) == len(validation) == 160
    assert {row["case_id"] for row in calibration}.isdisjoint(
        {row["case_id"] for row in validation}
    )
    assert Counter(row["category"] for row in calibration) == {
        category: CASES_PER_CATEGORY for category in CATEGORIES
    }
    assert all(row["schema_version"] == SCHEMA_VERSION for row in validation)
    assert all(row["selection_eligible"] is False for row in validation)
    assert all(row["synthetic"] is True for row in validation)


def test_v3_contract_contains_graded_roles_temporal_targets_and_actual_budget():
    rows = build_split("calibration")

    assert {row["temporal_target"] for row in rows} >= {"semantic", "latest", "as_of"}
    assert sum(row["order_sensitive"] for row in rows) == CASES_PER_CATEGORY
    for row in rows:
        segments = [segment for group in row["groups"] for segment in group["segments"]]
        ids = {segment["segment_id"] for segment in segments}
        assert row["return_budget"] == 3
        assert set(row["answer_ids"]).issubset(ids)
        assert set(row["supporting_ids"]).issubset(ids)
        assert set(row["stale_ids"]).issubset(ids)
        assert all("relevance_grade" in segment and "gold_role" in segment for segment in segments)


def test_v3_contains_long_late_evidence_and_subject_keys_without_cross_subject_labels():
    rows = build_split("calibration")
    long_cases = [row for row in rows if row["category"] == "long_turn_coreference"]
    subject_cases = [row for row in rows if row["category"] == "same_stream_different_subject"]

    assert all(
        max(len(segment["text"]) for segment in row["groups"][0]["segments"]) > 2048
        for row in long_cases
    )
    for row in subject_cases:
        segments = row["groups"][0]["segments"]
        keys = {segment["metadata"].get("ticket_id") for segment in segments}
        assert len(keys - {None}) == 2
        target = next(segment for segment in segments if segment["gold_role"] == "answer")
        stale = next(segment for segment in segments if segment["gold_role"] == "stale")
        assert target["metadata"]["ticket_id"] == stale["metadata"]["ticket_id"]


def test_v3_semantic_answers_start_inside_the_protected_return_pool():
    rows = build_split("calibration")
    for row in rows:
        if row["temporal_target"] != "semantic":
            continue
        segments = [segment for group in row["groups"] for segment in group["segments"]]
        control = sorted(segments, key=lambda value: value["base_score"], reverse=True)
        assert set(row["answer_ids"]) & {
            segment["segment_id"] for segment in control[:row["return_budget"]]
        }
