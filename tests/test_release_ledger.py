from __future__ import annotations

import sqlite3

import pytest

from evaluation.document_benchmark_metrics import GateResult
from evaluation.release_ledger import record_release_candidate, update_canary_status


def _candidate(tmp_path, monkeypatch):
    path = tmp_path / "ledger.sqlite3"
    monkeypatch.setenv("DOCUMENT_RELEASE_LEDGER_PATH", str(path))
    record_release_candidate(
        metadata={
            "run_id": "run-1", "code_version": "commit", "image_digest": "sha256:x",
            "index_hash": "index", "dataset_sha256": "dataset", "policy_config_hash": "policy",
        },
        gates=[GateResult("human_review_complete", True, 1.0, "==", 1.0)],
        report_path=tmp_path,
    )
    return path


def test_release_ledger_enforces_shadow_and_ordered_canary(tmp_path, monkeypatch):
    path = _candidate(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="7 days"):
        update_canary_status(run_id="run-1", stage="shadow", shadow_days=6, query_count=1000)

    update_canary_status(run_id="run-1", stage="shadow", shadow_days=7, query_count=1000)
    update_canary_status(run_id="run-1", stage="canary_5", query_count=100)
    update_canary_status(run_id="run-1", stage="canary_25", query_count=200)
    update_canary_status(run_id="run-1", stage="canary_100", query_count=500)
    update_canary_status(run_id="run-1", stage="promoted", query_count=1000)

    with sqlite3.connect(path) as connection:
        status = connection.execute(
            "SELECT candidate_status,canary_status FROM release_candidates WHERE run_id='run-1'"
        ).fetchone()
    assert status == ("production", "promoted")


def test_release_ledger_rolls_back_on_tenant_leak(tmp_path, monkeypatch):
    _candidate(tmp_path, monkeypatch)
    event = update_canary_status(
        run_id="run-1", stage="shadow", shadow_days=7, query_count=1000, scope_leaks=1
    )
    assert event["stage"] == "rolled_back"
    assert event["rollback_reasons"] == ["scope_leakage"]
