from __future__ import annotations

from scripts.build_evo_eval_v2_dataset import FAMILIES, SCHEMA_VERSION, build_split


def test_evo_eval_v2_has_disjoint_160_case_splits_and_all_families():
    calibration = build_split("calibration")
    validation = build_split("validation")

    assert len(calibration) == len(validation) == 160
    assert {row["schema_version"] for row in calibration + validation} == {SCHEMA_VERSION}
    assert {row["category"] for row in calibration} == set(FAMILIES)
    assert {row["case_id"] for row in calibration}.isdisjoint(
        {row["case_id"] for row in validation}
    )
    assert all(row["selection_eligible"] for row in calibration)
    assert not any(row["selection_eligible"] for row in validation)


def test_evo_eval_v2_labels_support_real_precision_and_temporal_targets():
    rows = build_split("validation")

    assert {row["temporal_target"] for row in rows} >= {"semantic", "latest", "as_of"}
    assert all(row["answer_ids"] for row in rows)
    assert all(row["supporting_ids"] for row in rows)
    assert all(len(row["relevant_ids"]) >= row["return_budget"] for row in rows)
    assert any(len(row["groups"]) > 1 for row in rows)
    assert all(
        set(row["answer_ids"]).isdisjoint(row["stale_ids"])
        for row in rows
    )


def test_evo_eval_v2_never_claims_real_query_release_eligibility():
    for split in ("calibration", "validation"):
        rows = build_split(split)
        assert {row["synthetic"] for row in rows} == {True}
        assert not any(row.get("source") == "sanitized_real_query" for row in rows)
