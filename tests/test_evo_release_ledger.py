from __future__ import annotations

import pytest

from evaluation.evo_release_ledger import (
    REQUIRED_ARTIFACTS,
    get_evo_release_state,
    record_evo_release_candidate,
    update_evo_rollout,
)


def _artifacts():
    return {key: f"value-{key}" for key in REQUIRED_ARTIFACTS}


def _signatures(value=True):
    return {"independent_judge": value, "human_review": value, "release_ledger": value}


def test_candidate_is_fail_closed_when_artifact_or_signature_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("EVO_RELEASE_LEDGER_PATH", str(tmp_path / "ledger.sqlite3"))
    artifacts = _artifacts()
    artifacts["model_sha256"] = ""
    result = record_evo_release_candidate(
        run_id="blocked", selected_model="0.8B", artifacts=artifacts,
        gate_results={"quality": True}, signatures=_signatures(False),
    )
    assert result["candidate_status"] == "blocked"
    assert "missing_artifact:model_sha256" in result["blocking_reasons"]
    with pytest.raises(ValueError, match="blocked candidate"):
        update_evo_rollout(run_id="blocked", surface="document", stage="shadow", shadow_days=7, query_count=1000)


def test_document_and_memory_roll_out_independently_and_failure_rolls_one_back(tmp_path, monkeypatch):
    monkeypatch.setenv("EVO_RELEASE_LEDGER_PATH", str(tmp_path / "ledger.sqlite3"))
    record_evo_release_candidate(
        run_id="candidate", selected_model="0.8B", artifacts=_artifacts(),
        gate_results={"quality": True, "security": True}, signatures=_signatures(),
    )
    with pytest.raises(ValueError, match="7 days and 1000"):
        update_evo_rollout(
            run_id="candidate", surface="document", stage="shadow", shadow_days=6, query_count=1000
        )
    update_evo_rollout(
        run_id="candidate", surface="document", stage="shadow", shadow_days=7, query_count=1000
    )
    memory = update_evo_rollout(
        run_id="candidate", surface="agent_memory", stage="shadow", shadow_days=7,
        query_count=1000, scope_leakage=1,
    )
    state = get_evo_release_state("candidate")
    assert state["surfaces"]["document"]["stage"] == "shadow"
    assert memory["applied_stage"] == "rolled_back"
    assert state["surfaces"]["agent_memory"]["stage"] == "rolled_back"
