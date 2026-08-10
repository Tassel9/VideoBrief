"""Append-oriented Release/Shadow/Canary ledger for Evo document and memory surfaces."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

from core.relational_db import connect as relational_connect, is_mysql_backend, relational_hint_path


SCHEMA_VERSION = "evo-release-ledger-v1"
SURFACES = {"document", "agent_memory"}
STAGES = ("not_started", "shadow", "canary_5", "canary_25", "canary_100", "promoted")
REQUIRED_ARTIFACTS = (
    "code_version",
    "control_report_sha256",
    "candidate_report_sha256",
    "release_dataset_sha256",
    "dev_dataset_sha256",
    "model_id",
    "model_revision",
    "model_sha256",
    "upstream_revision",
    "policy_config_hash",
)


def _path() -> Path:
    if is_mysql_backend():
        return Path(relational_hint_path())
    path = Path(os.getenv("EVO_RELEASE_LEDGER_PATH", "./data/evaluation/evo-release-ledger.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect():
    connection = relational_connect(str(_path()))
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS evo_release_candidates (
            run_id TEXT PRIMARY KEY,
            schema_version TEXT NOT NULL,
            candidate_status TEXT NOT NULL,
            selected_model TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS evo_surface_rollouts (
            run_id TEXT NOT NULL,
            surface TEXT NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(run_id, surface),
            FOREIGN KEY(run_id) REFERENCES evo_release_candidates(run_id)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS evo_rollout_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            surface TEXT NOT NULL,
            requested_stage TEXT NOT NULL,
            applied_stage TEXT NOT NULL,
            passed INTEGER NOT NULL,
            metrics_json TEXT NOT NULL,
            reasons_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    return connection


def record_evo_release_candidate(
    *,
    run_id: str,
    selected_model: str,
    artifacts: Mapping[str, Any],
    gate_results: Mapping[str, bool],
    signatures: Mapping[str, bool],
) -> Dict[str, Any]:
    if not run_id.strip():
        raise ValueError("run_id is required")
    if selected_model not in {"0.8B", "4B"}:
        raise ValueError("selected_model must be 0.8B or 4B")
    missing_artifacts = [key for key in REQUIRED_ARTIFACTS if not str(artifacts.get(key) or "").strip()]
    required_signatures = ("independent_judge", "human_review", "release_ledger")
    missing_signatures = [key for key in required_signatures if not bool(signatures.get(key))]
    failed_gates = [key for key, passed in gate_results.items() if not bool(passed)]
    reasons = (
        [f"missing_artifact:{key}" for key in missing_artifacts]
        + [f"failed_gate:{key}" for key in failed_gates]
        + [f"missing_signature:{key}" for key in missing_signatures]
    )
    now = datetime.now(timezone.utc).isoformat()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "selected_model": selected_model,
        "artifacts": dict(artifacts),
        "gate_results": dict(gate_results),
        "signatures": dict(signatures),
        "candidate_status": "eligible_for_shadow" if not reasons else "blocked",
        "blocking_reasons": reasons,
        "created_at": now,
    }
    connection = _connect()
    try:
        connection.execute(
            """
            INSERT INTO evo_release_candidates(
                run_id,schema_version,candidate_status,selected_model,payload_json,created_at
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                run_id, SCHEMA_VERSION, payload["candidate_status"], selected_model,
                json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str), now,
            ),
        )
        for surface in sorted(SURFACES):
            surface_payload = {"events": [], "rollback_reasons": []}
            connection.execute(
                """
                INSERT INTO evo_surface_rollouts(run_id,surface,stage,status,payload_json,updated_at)
                VALUES (?,?,?,?,?,?)
                """,
                (run_id, surface, "not_started", "pending", json.dumps(surface_payload), now),
            )
        connection.commit()
    finally:
        connection.close()
    return payload


def update_evo_rollout(
    *,
    run_id: str,
    surface: str,
    stage: str,
    shadow_days: float = 0.0,
    query_count: int = 0,
    quality_gate_passed: bool = True,
    scope_leakage: int = 0,
    evo_service_p95_ms: float = 0.0,
    e2e_p95_growth: float = 0.0,
    cost_growth: float = 0.0,
    availability: float = 1.0,
    note: str = "",
) -> Dict[str, Any]:
    if surface not in SURFACES:
        raise ValueError("surface must be document or agent_memory")
    if stage not in {*STAGES[1:], "rolled_back"}:
        raise ValueError("unsupported rollout stage")
    connection = _connect()
    try:
        candidate = connection.execute(
            "SELECT * FROM evo_release_candidates WHERE run_id = ?", (run_id,)
        ).fetchone()
        if candidate is None:
            raise KeyError(f"release candidate not found: {run_id}")
        if str(candidate["candidate_status"]) == "blocked":
            raise ValueError("blocked candidate cannot enter rollout")
        row = connection.execute(
            "SELECT * FROM evo_surface_rollouts WHERE run_id = ? AND surface = ?",
            (run_id, surface),
        ).fetchone()
        assert row is not None
        current = str(row["stage"])
        reasons = []
        if not quality_gate_passed:
            reasons.append("quality_gate")
        if int(scope_leakage) != 0:
            reasons.append("scope_partition_leakage")
        if float(evo_service_p95_ms) > 3000.0:
            reasons.append("evo_service_p95")
        if float(e2e_p95_growth) > 0.20:
            reasons.append("e2e_p95_growth")
        if float(cost_growth) > 0.20:
            reasons.append("cost_growth")
        if float(availability) < 0.99:
            reasons.append("service_availability")

        applied = "rolled_back" if reasons or stage == "rolled_back" else stage
        if applied != "rolled_back":
            expected_index = STAGES.index(current) + 1
            if expected_index >= len(STAGES) or stage != STAGES[expected_index]:
                raise ValueError(f"invalid rollout transition: {current} -> {stage}")
            if stage == "shadow" and (float(shadow_days) < 7.0 or int(query_count) < 1000):
                raise ValueError("shadow requires at least 7 days and 1000 queries")
        now = datetime.now(timezone.utc).isoformat()
        metrics = {
            "shadow_days": float(shadow_days),
            "query_count": int(query_count),
            "quality_gate_passed": bool(quality_gate_passed),
            "scope_leakage": int(scope_leakage),
            "evo_service_p95_ms": float(evo_service_p95_ms),
            "e2e_p95_growth": float(e2e_p95_growth),
            "cost_growth": float(cost_growth),
            "availability": float(availability),
        }
        event = {
            "surface": surface,
            "requested_stage": stage,
            "applied_stage": applied,
            "metrics": metrics,
            "rollback_reasons": reasons,
            "note": note,
            "recorded_at": now,
        }
        surface_payload = json.loads(str(row["payload_json"]))
        surface_payload.setdefault("events", []).append(event)
        surface_payload["rollback_reasons"] = reasons
        status = "rolled_back" if applied == "rolled_back" else "production" if applied == "promoted" else "active"
        connection.execute(
            """
            UPDATE evo_surface_rollouts SET stage = ?, status = ?, payload_json = ?, updated_at = ?
            WHERE run_id = ? AND surface = ?
            """,
            (applied, status, json.dumps(surface_payload, sort_keys=True), now, run_id, surface),
        )
        connection.execute(
            """
            INSERT INTO evo_rollout_events(
                run_id,surface,requested_stage,applied_stage,passed,metrics_json,reasons_json,created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                run_id, surface, stage, applied, int(applied != "rolled_back"),
                json.dumps(metrics, sort_keys=True), json.dumps(reasons), now,
            ),
        )
        connection.commit()
        return event
    finally:
        connection.close()


def get_evo_release_state(run_id: str) -> Dict[str, Any]:
    connection = _connect()
    try:
        candidate = connection.execute(
            "SELECT payload_json FROM evo_release_candidates WHERE run_id = ?", (run_id,)
        ).fetchone()
        if candidate is None:
            raise KeyError(run_id)
        surfaces = connection.execute(
            "SELECT surface,stage,status,payload_json FROM evo_surface_rollouts WHERE run_id = ?",
            (run_id,),
        ).fetchall()
        return {
            "candidate": json.loads(str(candidate["payload_json"])),
            "surfaces": {
                str(row["surface"]): {
                    "stage": row["stage"],
                    "status": row["status"],
                    "details": json.loads(str(row["payload_json"])),
                }
                for row in surfaces
            },
        }
    finally:
        connection.close()
