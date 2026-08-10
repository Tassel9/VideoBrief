"""Single append-oriented ledger for document/RAG production promotion evidence."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable

from core.relational_db import (
    connect as relational_connect,
    is_mysql_backend,
    relational_hint_path,
)


LEDGER_SCHEMA_VERSION = "release-ledger-v1"
CANARY_SEQUENCE = ("not_started", "shadow", "canary_5", "canary_25", "canary_100", "promoted")


def _database_hint() -> str:
    if is_mysql_backend():
        return relational_hint_path()
    path = Path(os.getenv("DOCUMENT_RELEASE_LEDGER_PATH", "./data/evaluation/release-ledger.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def record_release_candidate(
    *,
    metadata: Dict[str, Any],
    gates: Iterable[Any],
    report_path: str | Path,
) -> None:
    gate_rows = [gate.__dict__ if hasattr(gate, "__dict__") else dict(gate) for gate in gates]
    passed = all(bool(gate.get("passed")) for gate in gate_rows if gate.get("hard", True))
    human_gate = next((gate for gate in gate_rows if gate.get("name") == "human_review_complete"), {})
    payload = {
        "schema_version": LEDGER_SCHEMA_VERSION,
        "run_id": metadata.get("run_id"),
        "candidate_status": "eligible_for_canary" if passed else "blocked",
        "metadata": metadata,
        "gates": gate_rows,
        "report_path": str(Path(report_path).resolve()),
        "human_signed": bool(human_gate.get("passed")),
        "canary_status": "not_started",
        "rollback_version": os.getenv("DOCUMENT_EVAL_ROLLBACK_VERSION", ""),
    }
    connection = relational_connect(_database_hint())
    connection.row_factory = sqlite3.Row
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS release_candidates (
                run_id TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL,
                candidate_status TEXT NOT NULL,
                code_version TEXT NOT NULL,
                image_digest TEXT NOT NULL,
                index_hash TEXT NOT NULL,
                dataset_sha256 TEXT NOT NULL,
                policy_config_hash TEXT NOT NULL,
                human_signed INTEGER NOT NULL,
                canary_status TEXT NOT NULL,
                rollback_version TEXT NOT NULL,
                report_path TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO release_candidates (
                run_id,schema_version,candidate_status,code_version,image_digest,
                index_hash,dataset_sha256,policy_config_hash,human_signed,
                canary_status,rollback_version,report_path,payload_json,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO NOTHING
            """,
            (
                str(payload["run_id"]), LEDGER_SCHEMA_VERSION, payload["candidate_status"],
                str(metadata.get("code_version") or ""), str(metadata.get("image_digest") or ""),
                str(metadata.get("index_hash") or ""), str(metadata.get("dataset_sha256") or ""),
                str(metadata.get("policy_config_hash") or ""), int(payload["human_signed"]),
                payload["canary_status"], payload["rollback_version"], payload["report_path"],
                json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        connection.commit()
    finally:
        connection.close()


def update_canary_status(
    *,
    run_id: str,
    stage: str,
    shadow_days: float = 0.0,
    query_count: int = 0,
    scope_leaks: int = 0,
    error_rate_delta: float = 0.0,
    p95_delta: float = 0.0,
    cost_delta: float = 0.0,
    answer_delta: float = 0.0,
    faithfulness_delta: float = 0.0,
    note: str = "",
) -> Dict[str, Any]:
    """Advance one release candidate through fail-closed Shadow/Canary stages."""
    if stage not in {*CANARY_SEQUENCE[1:], "rolled_back"}:
        raise ValueError(f"unsupported canary stage: {stage}")
    connection = relational_connect(_database_hint())
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT * FROM release_candidates WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"release candidate not found: {run_id}")
        current = str(row["canary_status"])
        if str(row["candidate_status"]) not in {"eligible_for_canary", "canary", "production"}:
            raise ValueError("blocked candidate cannot enter canary")

        metrics = {
            "shadow_days": float(shadow_days),
            "query_count": int(query_count),
            "scope_leaks": int(scope_leaks),
            "error_rate_delta": float(error_rate_delta),
            "p95_delta": float(p95_delta),
            "cost_delta": float(cost_delta),
            "answer_delta": float(answer_delta),
            "faithfulness_delta": float(faithfulness_delta),
        }
        rollback_reasons = []
        if metrics["scope_leaks"]:
            rollback_reasons.append("scope_leakage")
        if metrics["error_rate_delta"] >= 0.01:
            rollback_reasons.append("error_rate_delta")
        if metrics["p95_delta"] > 0.20:
            rollback_reasons.append("p95_delta")
        if metrics["cost_delta"] > 0.20:
            rollback_reasons.append("cost_delta")
        if metrics["answer_delta"] < -0.02:
            rollback_reasons.append("answer_delta")
        if metrics["faithfulness_delta"] < -0.02:
            rollback_reasons.append("faithfulness_delta")
        target = "rolled_back" if rollback_reasons or stage == "rolled_back" else stage

        if target != "rolled_back":
            expected_index = CANARY_SEQUENCE.index(current) + 1
            if expected_index >= len(CANARY_SEQUENCE) or stage != CANARY_SEQUENCE[expected_index]:
                raise ValueError(f"invalid canary transition: {current} -> {stage}")
            if stage == "shadow" and (shadow_days < 7 or query_count < 1000):
                raise ValueError("shadow requires at least 7 days and 1000 queries")

        candidate_status = (
            "rolled_back" if target == "rolled_back"
            else "production" if target == "promoted"
            else "canary"
        )
        payload = json.loads(str(row["payload_json"]))
        event = {
            "stage": target,
            "requested_stage": stage,
            "metrics": metrics,
            "rollback_reasons": rollback_reasons,
            "note": note,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        payload.setdefault("canary_events", []).append(event)
        payload["canary_status"] = target
        payload["candidate_status"] = candidate_status
        connection.execute(
            """
            UPDATE release_candidates
            SET candidate_status = ?, canary_status = ?, payload_json = ?
            WHERE run_id = ?
            """,
            (candidate_status, target, json.dumps(payload, ensure_ascii=False, sort_keys=True), run_id),
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS release_canary_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                stage TEXT NOT NULL,
                passed INTEGER NOT NULL,
                metrics_json TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES release_candidates(run_id)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO release_canary_events(run_id,stage,passed,metrics_json,note,created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (
                run_id, target, int(not rollback_reasons and target != "rolled_back"),
                json.dumps(metrics, sort_keys=True), note, event["recorded_at"],
            ),
        )
        connection.commit()
        return event
    finally:
        connection.close()
