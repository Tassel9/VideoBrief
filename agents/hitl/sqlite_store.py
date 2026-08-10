"""Durable relational HITL store; the legacy module path remains API-compatible."""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from core.relational_db import connect as relational_connect, relational_hint_path

from agents.hitl.types import (
    DecisionConflictError,
    GateStatus,
    GateType,
    HumanDecisionType,
    InvalidTransitionError,
    LedgerStatus,
    NotFoundError,
    RunStatus,
    TERMINAL_RUN_STATUSES,
    VersionConflictError,
    canonical_hash,
    canonical_json,
    gate_status_for_decision,
    new_id,
    utc_now,
    validate_run_transition,
)


HITL_SCHEMA_VERSION = 2


class HITLStore:
    """Synchronous store with short transactions and explicit CAS operations."""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or relational_hint_path()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate()

    def _connect(self) -> sqlite3.Connection:
        conn = relational_connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _migrate(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS hitl_schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            parent_run_id TEXT,
            task_id TEXT,
            entrypoint TEXT NOT NULL,
            status TEXT NOT NULL,
            run_version INTEGER NOT NULL DEFAULT 1,
            lease_owner TEXT,
            lease_epoch INTEGER NOT NULL DEFAULT 0,
            lease_expires_at TEXT,
            next_checkpoint_version INTEGER NOT NULL DEFAULT 1,
            next_event_seq INTEGER NOT NULL DEFAULT 1,
            result_json TEXT,
            result_ref TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_agent_runs_tenant_status ON agent_runs(tenant_id, status, updated_at);
        CREATE INDEX IF NOT EXISTS ix_agent_runs_task ON agent_runs(task_id);

        CREATE TABLE IF NOT EXISTS agent_checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            parent_checkpoint_id TEXT,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            execution_id TEXT NOT NULL,
            run_version INTEGER NOT NULL,
            version INTEGER NOT NULL,
            boundary_type TEXT NOT NULL,
            state_json TEXT NOT NULL,
            state_hash TEXT NOT NULL,
            encryption_key_id TEXT,
            schema_version INTEGER NOT NULL,
            model_version TEXT,
            prompt_version TEXT,
            toolset_version TEXT,
            policy_version TEXT,
            size_bytes INTEGER NOT NULL,
            expires_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(run_id, version)
        );
        CREATE INDEX IF NOT EXISTS ix_checkpoints_run_created ON agent_checkpoints(run_id, created_at);

        CREATE TABLE IF NOT EXISTS agent_run_nodes (
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            plan_version INTEGER NOT NULL,
            node_id TEXT NOT NULL,
            execution_id TEXT NOT NULL,
            status TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            latest_checkpoint_id TEXT,
            result_ref TEXT,
            error TEXT,
            dependency_hash TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(run_id, plan_version, node_id)
        );

        CREATE TABLE IF NOT EXISTS agent_run_artifacts (
            artifact_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            artifact_type TEXT NOT NULL,
            storage_key TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            encryption_key_id TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT
        );

        CREATE TABLE IF NOT EXISTS human_gates (
            gate_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            execution_id TEXT NOT NULL,
            task_id TEXT,
            dag_node_id TEXT,
            gate_type TEXT NOT NULL,
            status TEXT NOT NULL,
            checkpoint_id TEXT NOT NULL REFERENCES agent_checkpoints(checkpoint_id),
            checkpoint_version INTEGER NOT NULL,
            tool_call_id TEXT,
            tool_name TEXT,
            canonical_payload_hash TEXT NOT NULL,
            subject_type TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            subject_version TEXT,
            subject_hash TEXT NOT NULL,
            original_payload_json TEXT NOT NULL,
            edited_payload_json TEXT,
            public_payload_json TEXT NOT NULL,
            risk_snapshot_json TEXT NOT NULL,
            reviewer_policy_json TEXT NOT NULL,
            parent_gate_id TEXT,
            lineage_kind TEXT,
            review_stage INTEGER NOT NULL DEFAULT 1,
            review_stage_count INTEGER NOT NULL DEFAULT 1,
            schema_version INTEGER NOT NULL,
            decision_id TEXT UNIQUE,
            decision_hash TEXT,
            decision_type TEXT,
            resolution_code TEXT,
            reason_code TEXT,
            reason_text TEXT,
            decided_by TEXT,
            decided_at TEXT,
            revocation_id TEXT UNIQUE,
            revocation_hash TEXT,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_gates_tenant_status ON human_gates(tenant_id, status, created_at);
        CREATE INDEX IF NOT EXISTS ix_gates_run_status ON human_gates(run_id, status);
        CREATE INDEX IF NOT EXISTS ix_gates_checkpoint ON human_gates(checkpoint_id, checkpoint_version);
        CREATE INDEX IF NOT EXISTS ix_gates_expiry ON human_gates(expires_at, status);

        CREATE TABLE IF NOT EXISTS approval_grants (
            grant_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            gate_id TEXT NOT NULL UNIQUE REFERENCES human_gates(gate_id),
            checkpoint_version INTEGER NOT NULL,
            tool_call_id TEXT NOT NULL,
            canonical_payload_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            consumed_by_ledger_id TEXT UNIQUE,
            lease_epoch INTEGER,
            issued_at TEXT NOT NULL,
            consumed_at TEXT,
            revoked_at TEXT
        );

        CREATE TABLE IF NOT EXISTS agent_run_control_requests (
            control_request_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            command TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            expected_run_version INTEGER NOT NULL,
            resulting_run_version INTEGER NOT NULL,
            resulting_status TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            reason_code TEXT,
            reason_text TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_run_events (
            event_id TEXT PRIMARY KEY,
            event_key TEXT NOT NULL UNIQUE,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            event_seq INTEGER NOT NULL,
            gate_id TEXT,
            execution_id TEXT,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            public_payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            available_at TEXT NOT NULL,
            claimed_by TEXT,
            claim_expires_at TEXT,
            processed_at TEXT,
            retry_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            dead_letter_at TEXT,
            UNIQUE(run_id, event_seq)
        );
        CREATE INDEX IF NOT EXISTS ix_events_run_seq ON agent_run_events(run_id, event_seq);
        CREATE INDEX IF NOT EXISTS ix_events_outbox ON agent_run_events(processed_at, available_at, claim_expires_at);

        CREATE TABLE IF NOT EXISTS tool_execution_ledger (
            ledger_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            execution_id TEXT NOT NULL,
            step_id TEXT,
            tool_call_id TEXT NOT NULL,
            lease_epoch INTEGER NOT NULL,
            tool_name TEXT NOT NULL,
            tool_version TEXT NOT NULL,
            canonical_params_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            provider_idempotency_key TEXT,
            resource_version TEXT,
            result_ref TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            committed_at TEXT,
            UNIQUE(tenant_id, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS human_feedback_events (
            feedback_event_id TEXT PRIMARY KEY,
            decision_id TEXT NOT NULL UNIQUE,
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
            gate_id TEXT NOT NULL REFERENCES human_gates(gate_id),
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT,
            edited_payload_json TEXT,
            decision_scope TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'unknown',
            scope_json TEXT NOT NULL,
            sensitivity TEXT NOT NULL,
            experience_event_id TEXT,
            created_at TEXT NOT NULL
        );
        """
        with self.transaction() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS docflow_schema_migrations(
                    component TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    checksum TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    PRIMARY KEY(component,version)
                )"""
            )
            checksum = hashlib.sha256(schema.encode("utf-8")).hexdigest()
            applied = conn.execute(
                "SELECT checksum FROM docflow_schema_migrations WHERE component='hitl' AND version=?",
                (HITL_SCHEMA_VERSION,),
            ).fetchone()
            if applied is not None and applied["checksum"] != checksum:
                raise RuntimeError("HITL migration checksum drift detected")
            conn.executescript(schema)
            gate_columns = {row[1] for row in conn.execute("PRAGMA table_info(human_gates)").fetchall()}
            if "revocation_hash" not in gate_columns:
                conn.execute("ALTER TABLE human_gates ADD COLUMN revocation_hash TEXT")
            conn.execute(
                "INSERT OR IGNORE INTO hitl_schema_migrations(version, applied_at) VALUES(?, ?)",
                (HITL_SCHEMA_VERSION, utc_now()),
            )
            conn.execute(
                """INSERT OR IGNORE INTO docflow_schema_migrations(component,version,checksum,applied_at)
                   VALUES('hitl',?,?,?)""",
                (HITL_SCHEMA_VERSION, checksum, utc_now()),
            )

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        for key in tuple(result):
            if key.endswith("_json") and result[key] is not None:
                result[key[:-5]] = json.loads(result[key])
        return result

    def create_run(
        self,
        *,
        tenant_id: str,
        user_id: str,
        request_id: str,
        entrypoint: str,
        run_id: str | None = None,
        parent_run_id: str | None = None,
        task_id: str | None = None,
        status: RunStatus = RunStatus.QUEUED,
    ) -> dict[str, Any]:
        run_id = run_id or new_id("run")
        now = utc_now()
        with self.transaction() as conn:
            conn.execute(
                """INSERT INTO agent_runs(
                    run_id,tenant_id,user_id,request_id,parent_run_id,task_id,entrypoint,status,
                    run_version,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,1,?,?)""",
                (run_id, tenant_id, user_id, request_id, parent_run_id, task_id, entrypoint, status.value, now, now),
            )
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"run:{run_id}:created",
                event_type="run_created",
                payload={"status": status.value},
                public_payload={"run_id": run_id, "status": status.value},
            )
        return self.get_run(run_id, tenant_id=tenant_id)

    def get_run(self, run_id: str, *, tenant_id: str | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            if tenant_id is None:
                row = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM agent_runs WHERE run_id=? AND tenant_id=?", (run_id, tenant_id)
                ).fetchone()
        result = self._dict(row)
        if result is None:
            raise NotFoundError("run not found")
        return result

    def list_runs(self, *, tenant_id: str, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM agent_runs WHERE tenant_id=? AND status=? ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, RunStatus(status).value, min(max(limit, 1), 500)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM agent_runs WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, min(max(limit, 1), 500)),
                ).fetchall()
        return [self._dict(row) for row in rows]  # type: ignore[misc]

    def list_runs_for_worker(self, *, status: RunStatus, limit: int = 100) -> list[dict[str, Any]]:
        """Internal cross-tenant queue scan; never expose this through an API."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_runs WHERE status=? ORDER BY updated_at LIMIT ?",
                (status.value, min(max(limit, 1), 500)),
            ).fetchall()
        return [self._dict(row) for row in rows]  # type: ignore[misc]

    def transition_run(
        self,
        run_id: str,
        *,
        expected_run_version: int,
        target: RunStatus,
        lease_epoch: int | None = None,
        result: Any = None,
        result_ref: str | None = None,
        error: str | None = None,
        event_type: str | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError("run not found")
            if int(row["run_version"]) != expected_run_version:
                raise VersionConflictError("stale run_version")
            if lease_epoch is not None and int(row["lease_epoch"]) != lease_epoch:
                raise VersionConflictError("stale lease_epoch")
            validate_run_transition(row["status"], target)
            now = utc_now()
            terminal = target in TERMINAL_RUN_STATUSES
            updated = conn.execute(
                """UPDATE agent_runs SET status=?, run_version=run_version+1, updated_at=?,
                    started_at=COALESCE(started_at, CASE WHEN ?='running' THEN ? END),
                    completed_at=CASE WHEN ? THEN ? ELSE completed_at END,
                    result_json=COALESCE(?, result_json),result_ref=COALESCE(?,result_ref),
                    error=COALESCE(?, error)
                   WHERE run_id=? AND run_version=?""",
                (
                    target.value,
                    now,
                    target.value,
                    now,
                    int(terminal),
                    now,
                    canonical_json(result) if result is not None else None,
                    result_ref,
                    error,
                    run_id,
                    expected_run_version,
                ),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("run CAS failed")
            if terminal:
                conn.execute(
                    "UPDATE human_gates SET status='cancelled',updated_at=? WHERE run_id=? AND status='pending'",
                    (now, run_id),
                )
                conn.execute(
                    "UPDATE approval_grants SET status='revoked',revoked_at=? WHERE run_id=? AND status='issued'",
                    (now, run_id),
                )
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"run:{run_id}:v{expected_run_version + 1}:{target.value}",
                event_type=event_type or f"run_{target.value}",
                payload={"status": target.value, "run_version": expected_run_version + 1},
                public_payload={"run_id": run_id, "status": target.value, "run_version": expected_run_version + 1},
            )
        return self.get_run(run_id)

    def claim_run(self, run_id: str, *, owner: str, lease_seconds: int = 60) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError("run not found")
            if row["status"] in {status.value for status in TERMINAL_RUN_STATUSES}:
                raise InvalidTransitionError("terminal run cannot be claimed")
            if row["lease_expires_at"] and row["lease_expires_at"] > now.isoformat() and row["lease_owner"] != owner:
                raise VersionConflictError("run lease is held by another worker")
            conn.execute(
                """UPDATE agent_runs SET lease_owner=?,lease_epoch=lease_epoch+1,lease_expires_at=?,updated_at=?
                   WHERE run_id=?""",
                (owner, expires, now.isoformat(), run_id),
            )
        return self.get_run(run_id)

    def heartbeat_run(
        self,
        run_id: str,
        *,
        owner: str,
        lease_epoch: int,
        lease_seconds: int,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.transaction() as conn:
            updated = conn.execute(
                """UPDATE agent_runs SET lease_expires_at=?,updated_at=?
                   WHERE run_id=? AND lease_owner=? AND lease_epoch=?
                   AND status NOT IN ('succeeded','failed','cancelled')""",
                (expires, now.isoformat(), run_id, owner, lease_epoch),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("run heartbeat lost its lease fence")
        return self.get_run(run_id)

    def create_checkpoint(
        self,
        *,
        run_id: str,
        execution_id: str,
        boundary_type: str,
        state_json: str,
        state_hash: str,
        encryption_key_id: str | None,
        schema_version: int,
        size_bytes: int,
        parent_checkpoint_id: str | None = None,
        definitions: dict[str, str] | None = None,
        expires_at: str | None = None,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        checkpoint_id = checkpoint_id or new_id("checkpoint")
        definitions = definitions or {}
        with self.transaction() as conn:
            run = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            if run is None:
                raise NotFoundError("run not found")
            version = int(run["next_checkpoint_version"])
            now = utc_now()
            conn.execute(
                """INSERT INTO agent_checkpoints(
                    checkpoint_id,parent_checkpoint_id,run_id,execution_id,run_version,version,boundary_type,
                    state_json,state_hash,encryption_key_id,schema_version,model_version,prompt_version,
                    toolset_version,policy_version,size_bytes,expires_at,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    checkpoint_id,
                    parent_checkpoint_id,
                    run_id,
                    execution_id,
                    run["run_version"],
                    version,
                    boundary_type,
                    state_json,
                    state_hash,
                    encryption_key_id,
                    schema_version,
                    definitions.get("model_version"),
                    definitions.get("prompt_version"),
                    definitions.get("toolset_version"),
                    definitions.get("policy_version"),
                    size_bytes,
                    expires_at,
                    now,
                ),
            )
            conn.execute(
                "UPDATE agent_runs SET next_checkpoint_version=next_checkpoint_version+1,updated_at=? WHERE run_id=?",
                (now, run_id),
            )
        return self.get_checkpoint(checkpoint_id)

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM agent_checkpoints WHERE checkpoint_id=?", (checkpoint_id,)).fetchone()
        result = self._dict(row)
        if result is None:
            raise NotFoundError("checkpoint not found")
        return result

    def create_interruption_atomic(
        self,
        *,
        run_id: str,
        execution_id: str,
        boundary_type: str,
        checkpoint_id: str,
        checkpoint_version: int,
        state_json: str,
        state_hash: str,
        encryption_key_id: str | None,
        schema_version: int,
        size_bytes: int,
        definitions: dict[str, str] | None,
        gates: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Commit checkpoint, all sibling Gates, and run interruption as one unit."""
        if not gates:
            raise ValueError("at least one gate is required")
        definitions = definitions or {}
        now = utc_now()
        with self.transaction() as conn:
            run = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            if run is None:
                raise NotFoundError("run not found")
            if int(run["next_checkpoint_version"]) != checkpoint_version:
                raise VersionConflictError("checkpoint version is stale")
            if run["status"] not in {RunStatus.RUNNING.value, RunStatus.RESUMING.value}:
                raise InvalidTransitionError(f"run cannot be interrupted from {run['status']}")
            conn.execute(
                """INSERT INTO agent_checkpoints(
                    checkpoint_id,parent_checkpoint_id,run_id,execution_id,run_version,version,boundary_type,
                    state_json,state_hash,encryption_key_id,schema_version,model_version,prompt_version,
                    toolset_version,policy_version,size_bytes,expires_at,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    checkpoint_id,
                    None,
                    run_id,
                    execution_id,
                    run["run_version"],
                    checkpoint_version,
                    boundary_type,
                    state_json,
                    state_hash,
                    encryption_key_id,
                    schema_version,
                    definitions.get("model_version"),
                    definitions.get("prompt_version"),
                    definitions.get("toolset_version"),
                    definitions.get("policy_version"),
                    size_bytes,
                    None,
                    now,
                ),
            )
            for gate in gates:
                gate_type = GateType(gate["gate_type"])
                conn.execute(
                    """INSERT INTO human_gates(
                        gate_id,tenant_id,user_id,run_id,execution_id,task_id,dag_node_id,gate_type,status,
                        checkpoint_id,checkpoint_version,tool_call_id,tool_name,canonical_payload_hash,
                        subject_type,subject_id,subject_version,subject_hash,original_payload_json,
                        public_payload_json,risk_snapshot_json,reviewer_policy_json,parent_gate_id,lineage_kind,
                        review_stage,review_stage_count,schema_version,expires_at,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        gate["gate_id"],
                        gate["tenant_id"],
                        gate["user_id"],
                        run_id,
                        execution_id,
                        gate.get("task_id"),
                        gate.get("dag_node_id"),
                        gate_type.value,
                        GateStatus.PENDING.value,
                        checkpoint_id,
                        checkpoint_version,
                        gate.get("tool_call_id", ""),
                        gate.get("tool_name", ""),
                        gate["canonical_payload_hash"],
                        gate["subject_type"],
                        gate["subject_id"],
                        gate.get("subject_version", ""),
                        gate["subject_hash"],
                        gate["original_payload_json"],
                        canonical_json(gate["public_payload"]),
                        canonical_json(gate.get("risk_snapshot", {})),
                        canonical_json(gate.get("reviewer_policy", {})),
                        gate.get("parent_gate_id"),
                        gate.get("lineage_kind"),
                        int(gate.get("review_stage", 1)),
                        int(gate.get("review_stage_count", 1)),
                        HITL_SCHEMA_VERSION,
                        gate["expires_at"],
                        now,
                        now,
                    ),
                )
                self._append_event(
                    conn,
                    run_id=run_id,
                    gate_id=gate["gate_id"],
                    execution_id=execution_id,
                    event_key=f"gate:{gate['gate_id']}:created",
                    event_type="gate_created",
                    payload={"gate_id": gate["gate_id"], "gate_type": gate_type.value},
                    public_payload={
                        "gate_id": gate["gate_id"],
                        "gate_type": gate_type.value,
                        **gate["public_payload"],
                    },
                )
            next_run_version = int(run["run_version"]) + 1
            conn.execute(
                """UPDATE agent_runs SET status=?,run_version=?,next_checkpoint_version=?,updated_at=?
                   WHERE run_id=? AND run_version=?""",
                (
                    RunStatus.WAITING_HUMAN.value,
                    next_run_version,
                    checkpoint_version + 1,
                    now,
                    run_id,
                    run["run_version"],
                ),
            )
            self._append_event(
                conn,
                run_id=run_id,
                execution_id=execution_id,
                event_key=f"run:{run_id}:interrupted:v{next_run_version}",
                event_type="run_interrupted",
                payload={"run_id": run_id, "checkpoint_id": checkpoint_id},
                public_payload={
                    "run_id": run_id,
                    "status": RunStatus.WAITING_HUMAN.value,
                    "checkpoint_version": checkpoint_version,
                    "gate_ids": [gate["gate_id"] for gate in gates],
                },
            )
        return self.get_checkpoint(checkpoint_id), [self.get_gate(gate["gate_id"]) for gate in gates]

    def latest_checkpoint(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_checkpoints WHERE run_id=? ORDER BY version DESC LIMIT 1", (run_id,)
            ).fetchone()
        return self._dict(row)

    def create_artifact(
        self,
        *,
        artifact_id: str,
        tenant_id: str,
        user_id: str,
        run_id: str,
        artifact_type: str,
        storage_key: str,
        content_hash: str,
        size_bytes: int,
        encryption_key_id: str | None,
        expires_at: str | None,
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            run = conn.execute(
                "SELECT tenant_id,user_id FROM agent_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if run is None:
                raise NotFoundError("run not found")
            if run["tenant_id"] != tenant_id or run["user_id"] != user_id:
                raise VersionConflictError("artifact owner/run binding mismatch")
            conn.execute(
                """INSERT INTO agent_run_artifacts(
                    artifact_id,tenant_id,user_id,run_id,artifact_type,storage_key,content_hash,
                    size_bytes,encryption_key_id,status,created_at,expires_at
                ) VALUES(?,?,?,?,?,?,?,?,?,'active',?,?)""",
                (
                    artifact_id,
                    tenant_id,
                    user_id,
                    run_id,
                    artifact_type,
                    storage_key,
                    content_hash,
                    size_bytes,
                    encryption_key_id,
                    utc_now(),
                    expires_at,
                ),
            )
        return self.get_artifact(artifact_id, tenant_id=tenant_id)

    def get_artifact(self, artifact_id: str, *, tenant_id: str | None = None) -> dict[str, Any]:
        query = "SELECT * FROM agent_run_artifacts WHERE artifact_id=?"
        params: tuple[Any, ...] = (artifact_id,)
        if tenant_id is not None:
            query += " AND tenant_id=?"
            params += (tenant_id,)
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        artifact = self._dict(row)
        if artifact is None:
            raise NotFoundError("artifact not found")
        return artifact

    def create_gate(
        self,
        *,
        tenant_id: str,
        user_id: str,
        run_id: str,
        execution_id: str,
        checkpoint_id: str,
        checkpoint_version: int,
        gate_type: GateType,
        original_payload_json: str,
        canonical_payload_hash: str,
        subject_type: str,
        subject_id: str,
        subject_hash: str,
        public_payload: dict[str, Any],
        risk_snapshot: dict[str, Any],
        reviewer_policy: dict[str, Any],
        expires_at: str,
        tool_call_id: str = "",
        tool_name: str = "",
        task_id: str | None = None,
        dag_node_id: str | None = None,
        subject_version: str = "",
        parent_gate_id: str | None = None,
        lineage_kind: str | None = None,
        review_stage: int = 1,
        review_stage_count: int = 1,
        gate_id: str | None = None,
    ) -> dict[str, Any]:
        gate_id = gate_id or new_id("gate")
        now = utc_now()
        with self.transaction() as conn:
            checkpoint = conn.execute(
                "SELECT run_id,version FROM agent_checkpoints WHERE checkpoint_id=?", (checkpoint_id,)
            ).fetchone()
            if checkpoint is None or checkpoint["run_id"] != run_id or int(checkpoint["version"]) != checkpoint_version:
                raise VersionConflictError("gate checkpoint binding is stale")
            conn.execute(
                """INSERT INTO human_gates(
                    gate_id,tenant_id,user_id,run_id,execution_id,task_id,dag_node_id,gate_type,status,
                    checkpoint_id,checkpoint_version,tool_call_id,tool_name,canonical_payload_hash,
                    subject_type,subject_id,subject_version,subject_hash,original_payload_json,
                    public_payload_json,risk_snapshot_json,reviewer_policy_json,parent_gate_id,lineage_kind,
                    review_stage,review_stage_count,schema_version,expires_at,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    gate_id,
                    tenant_id,
                    user_id,
                    run_id,
                    execution_id,
                    task_id,
                    dag_node_id,
                    gate_type.value,
                    GateStatus.PENDING.value,
                    checkpoint_id,
                    checkpoint_version,
                    tool_call_id,
                    tool_name,
                    canonical_payload_hash,
                    subject_type,
                    subject_id,
                    subject_version,
                    subject_hash,
                    original_payload_json,
                    canonical_json(public_payload),
                    canonical_json(risk_snapshot),
                    canonical_json(reviewer_policy),
                    parent_gate_id,
                    lineage_kind,
                    review_stage,
                    review_stage_count,
                    HITL_SCHEMA_VERSION,
                    expires_at,
                    now,
                    now,
                ),
            )
            self._append_event(
                conn,
                run_id=run_id,
                gate_id=gate_id,
                execution_id=execution_id,
                event_key=f"gate:{gate_id}:created",
                event_type="gate_created",
                payload={"gate_id": gate_id, "gate_type": gate_type.value},
                public_payload={"gate_id": gate_id, "gate_type": gate_type.value, **public_payload},
            )
        return self.get_gate(gate_id)

    def get_gate(self, gate_id: str, *, tenant_id: str | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            query = "SELECT * FROM human_gates WHERE gate_id=?"
            params: tuple[Any, ...] = (gate_id,)
            if tenant_id is not None:
                query += " AND tenant_id=?"
                params += (tenant_id,)
            row = conn.execute(query, params).fetchone()
        result = self._dict(row)
        if result is None:
            raise NotFoundError("gate not found")
        return result

    def list_gates(
        self,
        *,
        tenant_id: str,
        status: str | None = GateStatus.PENDING.value,
        run_id: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["tenant_id=?"]
        params: list[Any] = [tenant_id]
        if status:
            clauses.append("status=?")
            params.append(GateStatus(status).value)
        if run_id:
            clauses.append("run_id=?")
            params.append(run_id)
        if task_id:
            clauses.append("task_id=?")
            params.append(task_id)
        if cursor:
            cursor_created_at, _, cursor_gate_id = cursor.partition("\n")
            if not cursor_gate_id:
                raise ValueError("invalid gate cursor")
            clauses.append("(created_at<? OR (created_at=? AND gate_id<?))")
            params.extend((cursor_created_at, cursor_created_at, cursor_gate_id))
        params.append(min(max(limit, 1), 500))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM human_gates WHERE {' AND '.join(clauses)} ORDER BY created_at DESC,gate_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._dict(row) for row in rows]  # type: ignore[misc]

    def decide_gate(
        self,
        *,
        gate_id: str,
        expected_checkpoint_version: int,
        decision_id: str,
        decision: HumanDecisionType,
        decision_hash: str,
        decided_by: str,
        reason_code: str = "",
        reason_text: str = "",
        resolution_code: str = "",
        edited_payload_json: str | None = None,
        edited_payload_hash: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as conn:
            duplicate = conn.execute("SELECT * FROM human_gates WHERE decision_id=?", (decision_id,)).fetchone()
            if duplicate is not None:
                if duplicate["decision_hash"] != decision_hash:
                    raise DecisionConflictError("decision_id was reused with different content")
                return self._dict(duplicate)  # type: ignore[return-value]
            gate = conn.execute("SELECT * FROM human_gates WHERE gate_id=?", (gate_id,)).fetchone()
            if gate is None:
                raise NotFoundError("gate not found")
            if gate["status"] != GateStatus.PENDING.value:
                raise DecisionConflictError(f"gate is already {gate['status']}")
            if int(gate["checkpoint_version"]) != expected_checkpoint_version:
                raise VersionConflictError("stale checkpoint_version")
            if gate["expires_at"] <= now:
                raise DecisionConflictError("gate has expired")
            new_status = gate_status_for_decision(
                GateType(gate["gate_type"]), decision, resolution_code=resolution_code
            )
            payload_hash = edited_payload_hash or gate["canonical_payload_hash"]
            updated = conn.execute(
                """UPDATE human_gates SET status=?,decision_id=?,decision_hash=?,decision_type=?,
                    resolution_code=?,reason_code=?,reason_text=?,edited_payload_json=?,decided_by=?,
                    decided_at=?,updated_at=?,canonical_payload_hash=?
                   WHERE gate_id=? AND status='pending' AND checkpoint_version=?""",
                (
                    new_status.value,
                    decision_id,
                    decision_hash,
                    decision.value,
                    resolution_code,
                    reason_code,
                    reason_text,
                    edited_payload_json,
                    decided_by,
                    now,
                    now,
                    payload_hash,
                    gate_id,
                    expected_checkpoint_version,
                ),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("gate decision CAS failed")
            grant_id = None
            final_review = int(gate["review_stage"]) >= int(gate["review_stage_count"])
            if decision in {HumanDecisionType.APPROVE, HumanDecisionType.MODIFY} and final_review and gate["tool_call_id"]:
                grant_id = new_id("grant")
                conn.execute(
                    """INSERT INTO approval_grants(
                        grant_id,tenant_id,run_id,gate_id,checkpoint_version,tool_call_id,
                        canonical_payload_hash,status,issued_at
                    ) VALUES(?,?,?,?,?,?,?,'issued',?)""",
                    (
                        grant_id,
                        gate["tenant_id"],
                        gate["run_id"],
                        gate_id,
                        gate["checkpoint_version"],
                        gate["tool_call_id"],
                        payload_hash,
                        now,
                    ),
                )
            next_gate_id = None
            if decision in {HumanDecisionType.APPROVE, HumanDecisionType.MODIFY} and not final_review:
                next_gate_id = new_id("gate")
                policy = json.loads(gate["reviewer_policy_json"] or "{}")
                stages = policy.get("stages") if isinstance(policy.get("stages"), list) else []
                next_stage = int(gate["review_stage"]) + 1
                next_policy = dict(policy)
                if len(stages) >= next_stage and isinstance(stages[next_stage - 1], dict):
                    next_policy.update(stages[next_stage - 1])
                    next_policy["stages"] = stages
                conn.execute(
                    """INSERT INTO human_gates(
                        gate_id,tenant_id,user_id,run_id,execution_id,task_id,dag_node_id,gate_type,status,
                        checkpoint_id,checkpoint_version,tool_call_id,tool_name,canonical_payload_hash,
                        subject_type,subject_id,subject_version,subject_hash,original_payload_json,
                        public_payload_json,risk_snapshot_json,reviewer_policy_json,parent_gate_id,lineage_kind,
                        review_stage,review_stage_count,schema_version,expires_at,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        next_gate_id,
                        gate["tenant_id"],
                        gate["user_id"],
                        gate["run_id"],
                        gate["execution_id"],
                        gate["task_id"],
                        gate["dag_node_id"],
                        gate["gate_type"],
                        GateStatus.PENDING.value,
                        gate["checkpoint_id"],
                        gate["checkpoint_version"],
                        gate["tool_call_id"],
                        gate["tool_name"],
                        payload_hash,
                        gate["subject_type"],
                        gate["subject_id"],
                        gate["subject_version"],
                        gate["subject_hash"],
                        edited_payload_json or gate["original_payload_json"],
                        gate["public_payload_json"],
                        gate["risk_snapshot_json"],
                        canonical_json(next_policy),
                        gate_id,
                        "next_review",
                        next_stage,
                        gate["review_stage_count"],
                        HITL_SCHEMA_VERSION,
                        gate["expires_at"],
                        now,
                        now,
                    ),
                )
                public = json.loads(gate["public_payload_json"] or "{}")
                self._append_event(
                    conn,
                    run_id=gate["run_id"],
                    gate_id=next_gate_id,
                    execution_id=gate["execution_id"],
                    event_key=f"gate:{next_gate_id}:created",
                    event_type="gate_created",
                    payload={"gate_id": next_gate_id, "parent_gate_id": gate_id, "review_stage": next_stage},
                    public_payload={
                        "gate_id": next_gate_id,
                        "gate_type": gate["gate_type"],
                        "review_stage": next_stage,
                        **public,
                    },
                )
            self._append_event(
                conn,
                run_id=gate["run_id"],
                gate_id=gate_id,
                execution_id=gate["execution_id"],
                event_key=f"gate:{gate_id}:decision:{decision_id}",
                event_type="gate_decided",
                payload={
                    "decision_id": decision_id,
                    "decision": decision.value,
                    "grant_id": grant_id,
                    "next_gate_id": next_gate_id,
                },
                public_payload={
                    "gate_id": gate_id,
                    "status": new_status.value,
                    "decision": decision.value,
                    "decision_id": decision_id,
                },
            )
        return self.get_gate(gate_id)

    def consume_grant(
        self,
        *,
        gate_id: str,
        tenant_id: str,
        run_id: str,
        execution_id: str,
        step_id: str,
        tool_call_id: str,
        tool_name: str,
        tool_version: str,
        canonical_params_hash: str,
        idempotency_key: str,
        lease_epoch: int,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM tool_execution_ledger WHERE tenant_id=? AND idempotency_key=?",
                (tenant_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["canonical_params_hash"] != canonical_params_hash or existing["tool_call_id"] != tool_call_id:
                    raise DecisionConflictError("idempotency key collision")
                return self._dict(existing)  # type: ignore[return-value]
            grant = conn.execute(
                "SELECT * FROM approval_grants WHERE gate_id=? AND tenant_id=? AND run_id=?",
                (gate_id, tenant_id, run_id),
            ).fetchone()
            if grant is None or grant["status"] != "issued":
                raise DecisionConflictError("approval grant is unavailable or already consumed")
            if grant["tool_call_id"] != tool_call_id or grant["canonical_payload_hash"] != canonical_params_hash:
                raise DecisionConflictError("approval grant binding mismatch")
            run = conn.execute("SELECT lease_epoch,status FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
            if run is None or int(run["lease_epoch"]) != lease_epoch:
                raise VersionConflictError("stale lease_epoch")
            ledger_id = new_id("ledger")
            conn.execute(
                """INSERT INTO tool_execution_ledger(
                    ledger_id,idempotency_key,tenant_id,run_id,execution_id,step_id,tool_call_id,
                    lease_epoch,tool_name,tool_version,canonical_params_hash,status,
                    provider_idempotency_key,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ledger_id,
                    idempotency_key,
                    tenant_id,
                    run_id,
                    execution_id,
                    step_id,
                    tool_call_id,
                    lease_epoch,
                    tool_name,
                    tool_version,
                    canonical_params_hash,
                    LedgerStatus.PREPARED.value,
                    idempotency_key,
                    now,
                    now,
                ),
            )
            updated = conn.execute(
                """UPDATE approval_grants SET status='consumed',consumed_by_ledger_id=?,lease_epoch=?,consumed_at=?
                   WHERE grant_id=? AND status='issued'""",
                (ledger_id, lease_epoch, now, grant["grant_id"]),
            )
            if updated.rowcount != 1:
                raise DecisionConflictError("approval grant consumption race lost")
        return self.get_ledger(ledger_id)

    def transition_ledger(
        self,
        ledger_id: str,
        *,
        expected: LedgerStatus,
        target: LedgerStatus,
        lease_epoch: int,
        result_ref: str | None = None,
        error: str | None = None,
        resource_version: str | None = None,
    ) -> dict[str, Any]:
        allowed = {
            LedgerStatus.PREPARED: {LedgerStatus.EXECUTING, LedgerStatus.FAILED},
            LedgerStatus.EXECUTING: {LedgerStatus.COMMITTED, LedgerStatus.FAILED, LedgerStatus.UNKNOWN},
            LedgerStatus.UNKNOWN: {LedgerStatus.COMMITTED, LedgerStatus.FAILED, LedgerStatus.PREPARED},
            LedgerStatus.COMMITTED: set(),
            LedgerStatus.FAILED: set(),
        }
        if target not in allowed[expected]:
            raise InvalidTransitionError(f"ledger cannot transition {expected.value} -> {target.value}")
        now = utc_now()
        with self.transaction() as conn:
            ledger = conn.execute("SELECT * FROM tool_execution_ledger WHERE ledger_id=?", (ledger_id,)).fetchone()
            if ledger is None:
                raise NotFoundError("ledger not found")
            run = conn.execute("SELECT lease_epoch FROM agent_runs WHERE run_id=?", (ledger["run_id"],)).fetchone()
            if run is None or int(run["lease_epoch"]) != lease_epoch or int(ledger["lease_epoch"]) != lease_epoch:
                raise VersionConflictError("stale ledger fencing token")
            updated = conn.execute(
                """UPDATE tool_execution_ledger SET status=?,result_ref=COALESCE(?,result_ref),
                    error=COALESCE(?,error),resource_version=COALESCE(?,resource_version),updated_at=?,
                    committed_at=CASE WHEN ?='committed' THEN ? ELSE committed_at END
                   WHERE ledger_id=? AND status=? AND lease_epoch=?""",
                (
                    target.value,
                    result_ref,
                    error,
                    resource_version,
                    now,
                    target.value,
                    now,
                    ledger_id,
                    expected.value,
                    lease_epoch,
                ),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("ledger CAS failed")
        return self.get_ledger(ledger_id)

    def get_ledger(self, ledger_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tool_execution_ledger WHERE ledger_id=?", (ledger_id,)).fetchone()
        result = self._dict(row)
        if result is None:
            raise NotFoundError("ledger not found")
        return result

    def has_executing_ledger(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM tool_execution_ledger WHERE run_id=? AND status='executing' LIMIT 1",
                (run_id,),
            ).fetchone()
        return row is not None

    def record_feedback(
        self,
        *,
        decision_id: str,
        run_id: str,
        gate_id: str,
        tenant_id: str,
        user_id: str,
        decision: str,
        reason: str,
        edited_payload_json: str | None,
        decision_scope: str,
        scope: dict[str, Any],
        sensitivity: str = "unknown",
        experience_event_id: str | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM human_feedback_events WHERE decision_id=?", (decision_id,)
            ).fetchone()
            if existing is not None:
                return self._dict(existing)  # type: ignore[return-value]
            feedback_event_id = new_id("feedback_event")
            conn.execute(
                """INSERT INTO human_feedback_events(
                    feedback_event_id,decision_id,run_id,gate_id,tenant_id,user_id,decision,reason,
                    edited_payload_json,decision_scope,outcome,scope_json,sensitivity,
                    experience_event_id,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,'unknown',?,?,?,?)""",
                (
                    feedback_event_id,
                    decision_id,
                    run_id,
                    gate_id,
                    tenant_id,
                    user_id,
                    decision,
                    reason,
                    edited_payload_json,
                    decision_scope,
                    canonical_json(scope),
                    sensitivity,
                    experience_event_id,
                    utc_now(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM human_feedback_events WHERE feedback_event_id=?",
                (feedback_event_id,),
            ).fetchone()
        return self._dict(row)  # type: ignore[return-value]

    def control_run(
        self,
        *,
        control_request_id: str,
        tenant_id: str,
        run_id: str,
        command: str,
        expected_run_version: int,
        requested_by: str,
        reason_code: str = "",
        reason_text: str = "",
    ) -> dict[str, Any]:
        request_data = {
            "tenant_id": tenant_id,
            "run_id": run_id,
            "command": command,
            "expected_run_version": expected_run_version,
            "requested_by": requested_by,
            "reason_code": reason_code,
            "reason_text": reason_text,
        }
        request_hash = canonical_hash(request_data)
        targets = {"pause": RunStatus.PAUSING, "resume": RunStatus.RESUMING, "cancel": RunStatus.CANCELLING}
        if command not in targets:
            raise ValueError("command must be pause, resume, or cancel")
        now = utc_now()
        with self.transaction() as conn:
            duplicate = conn.execute(
                "SELECT * FROM agent_run_control_requests WHERE control_request_id=?", (control_request_id,)
            ).fetchone()
            if duplicate is not None:
                if duplicate["request_hash"] != request_hash:
                    raise DecisionConflictError("control_request_id was reused with different content")
                return self._dict(duplicate)  # type: ignore[return-value]
            run = conn.execute(
                "SELECT * FROM agent_runs WHERE run_id=? AND tenant_id=?", (run_id, tenant_id)
            ).fetchone()
            if run is None:
                raise NotFoundError("run not found")
            if int(run["run_version"]) != expected_run_version:
                raise VersionConflictError("stale run_version")
            target = targets[command]
            if command == "resume" and run["status"] != RunStatus.PAUSED.value:
                raise InvalidTransitionError(
                    "ordinary resume is only valid for paused runs; resolve pending human gates first"
                )
            validate_run_transition(run["status"], target)
            updated = conn.execute(
                """UPDATE agent_runs SET status=?,run_version=run_version+1,updated_at=?
                   WHERE run_id=? AND run_version=?""",
                (target.value, now, run_id, expected_run_version),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("run control CAS failed")
            resulting_version = expected_run_version + 1
            conn.execute(
                """INSERT INTO agent_run_control_requests(
                    control_request_id,tenant_id,run_id,command,request_hash,expected_run_version,
                    resulting_run_version,resulting_status,requested_by,reason_code,reason_text,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    control_request_id,
                    tenant_id,
                    run_id,
                    command,
                    request_hash,
                    expected_run_version,
                    resulting_version,
                    target.value,
                    requested_by,
                    reason_code,
                    reason_text,
                    now,
                ),
            )
            if command == "cancel":
                conn.execute(
                    "UPDATE human_gates SET status='cancelled',updated_at=? WHERE run_id=? AND status='pending'",
                    (now, run_id),
                )
                conn.execute(
                    "UPDATE approval_grants SET status='revoked',revoked_at=? WHERE run_id=? AND status='issued'",
                    (now, run_id),
                )
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"control:{control_request_id}",
                event_type=f"run_{command}_requested",
                payload=request_data,
                public_payload={"run_id": run_id, "status": target.value, "run_version": resulting_version},
            )
        return self.get_run(run_id, tenant_id=tenant_id)

    def expire_pending_gates(self, *, now: str | None = None) -> int:
        current = now or utc_now()
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM human_gates WHERE status='pending' AND expires_at<=?", (current,)
            ).fetchall()
            affected_runs: set[str] = set()
            for gate in rows:
                affected_runs.add(gate["run_id"])
                conn.execute(
                    "UPDATE human_gates SET status='expired',updated_at=? WHERE gate_id=? AND status='pending'",
                    (current, gate["gate_id"]),
                )
                conn.execute(
                    "UPDATE approval_grants SET status='expired',revoked_at=? WHERE gate_id=? AND status='issued'",
                    (current, gate["gate_id"]),
                )
                self._append_event(
                    conn,
                    run_id=gate["run_id"],
                    gate_id=gate["gate_id"],
                    execution_id=gate["execution_id"],
                    event_key=f"gate:{gate['gate_id']}:expired",
                    event_type="gate_expired",
                    payload={"gate_id": gate["gate_id"]},
                    public_payload={"gate_id": gate["gate_id"], "status": "expired"},
                )
            for run_id in affected_runs:
                remaining = conn.execute(
                    "SELECT 1 FROM human_gates WHERE run_id=? AND status='pending' LIMIT 1", (run_id,)
                ).fetchone()
                run = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
                if remaining is None and run is not None and run["status"] == RunStatus.WAITING_HUMAN.value:
                    conn.execute(
                        """UPDATE agent_runs SET status='failed',run_version=run_version+1,
                            error='human gate expired',updated_at=?,completed_at=? WHERE run_id=?""",
                        (current, current, run_id),
                    )
                    conn.execute(
                        "UPDATE approval_grants SET status='expired',revoked_at=? WHERE run_id=? AND status='issued'",
                        (current, run_id),
                    )
                    self._append_event(
                        conn,
                        run_id=run_id,
                        event_key=f"run:{run_id}:gate-expired:v{int(run['run_version']) + 1}",
                        event_type="run_failed",
                        payload={"reason_code": "gate_expired"},
                        public_payload={"run_id": run_id, "status": "failed", "reason_code": "gate_expired"},
                    )
        return len(rows)

    def revoke_gate(
        self,
        *,
        gate_id: str,
        tenant_id: str,
        revocation_id: str,
        expected_checkpoint_version: int,
        revoked_by: str,
        reason_code: str,
        reason_text: str = "",
    ) -> dict[str, Any]:
        request_hash = canonical_hash(
            {
                "gate_id": gate_id,
                "expected_checkpoint_version": expected_checkpoint_version,
                "reason_code": reason_code,
                "reason_text": reason_text,
            }
        )
        now = utc_now()
        with self.transaction() as conn:
            duplicate = conn.execute(
                "SELECT * FROM human_gates WHERE revocation_id=?", (revocation_id,)
            ).fetchone()
            if duplicate is not None:
                if duplicate["revocation_hash"] != request_hash:
                    raise DecisionConflictError("revocation_id was reused with different content")
                return self._dict(duplicate)  # type: ignore[return-value]
            gate = conn.execute(
                "SELECT * FROM human_gates WHERE gate_id=? AND tenant_id=?", (gate_id, tenant_id)
            ).fetchone()
            if gate is None:
                raise NotFoundError("gate not found")
            if gate["status"] != GateStatus.PENDING.value:
                raise DecisionConflictError("only pending gates can be revoked")
            if int(gate["checkpoint_version"]) != expected_checkpoint_version:
                raise VersionConflictError("stale checkpoint_version")
            updated = conn.execute(
                """UPDATE human_gates SET status='revoked',revocation_id=?,revocation_hash=?,
                    reason_code=?,reason_text=?,decided_by=?,decided_at=?,updated_at=?
                   WHERE gate_id=? AND status='pending' AND checkpoint_version=?""",
                (
                    revocation_id,
                    request_hash,
                    reason_code,
                    reason_text,
                    revoked_by,
                    now,
                    now,
                    gate_id,
                    expected_checkpoint_version,
                ),
            )
            if updated.rowcount != 1:
                raise VersionConflictError("gate revoke CAS failed")
            conn.execute(
                "UPDATE approval_grants SET status='revoked',revoked_at=? WHERE gate_id=? AND status='issued'",
                (now, gate_id),
            )
            self._append_event(
                conn,
                run_id=gate["run_id"],
                gate_id=gate_id,
                execution_id=gate["execution_id"],
                event_key=f"gate:{gate_id}:revoked:{revocation_id}",
                event_type="gate_revoked",
                payload={"gate_id": gate_id, "revocation_id": revocation_id},
                public_payload={"gate_id": gate_id, "status": "revoked", "revocation_id": revocation_id},
            )
        return self.get_gate(gate_id, tenant_id=tenant_id)

    def list_events(self, *, run_id: str, tenant_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT e.* FROM agent_run_events e JOIN agent_runs r ON r.run_id=e.run_id
                   WHERE e.run_id=? AND r.tenant_id=? AND e.event_seq>? ORDER BY e.event_seq LIMIT ?""",
                (run_id, tenant_id, max(after_seq, 0), min(max(limit, 1), 1000)),
            ).fetchall()
        return [self._dict(row) for row in rows]  # type: ignore[misc]

    def claim_events(
        self,
        *,
        worker_id: str,
        limit: int = 100,
        lease_seconds: int = 30,
        now: str | None = None,
    ) -> list[dict[str, Any]]:
        current = now or utc_now()
        lease_until = (
            datetime.fromisoformat(current) + timedelta(seconds=lease_seconds)
        ).isoformat()
        with self.transaction() as conn:
            rows = conn.execute(
                """SELECT event_id FROM agent_run_events
                   WHERE processed_at IS NULL AND dead_letter_at IS NULL AND available_at<=?
                   AND (claimed_by IS NULL OR claim_expires_at<=?)
                   ORDER BY available_at,event_seq LIMIT ?""",
                (current, current, min(max(limit, 1), 500)),
            ).fetchall()
            claimed: list[sqlite3.Row] = []
            for row in rows:
                updated = conn.execute(
                    """UPDATE agent_run_events SET claimed_by=?,claim_expires_at=?
                       WHERE event_id=? AND processed_at IS NULL AND dead_letter_at IS NULL
                       AND (claimed_by IS NULL OR claim_expires_at<=?)""",
                    (worker_id, lease_until, row["event_id"], current),
                )
                if updated.rowcount == 1:
                    claimed_row = conn.execute(
                        "SELECT * FROM agent_run_events WHERE event_id=?", (row["event_id"],)
                    ).fetchone()
                    if claimed_row is not None:
                        claimed.append(claimed_row)
        return [self._dict(row) for row in claimed]  # type: ignore[misc]

    def complete_event(self, event_id: str, *, worker_id: str) -> bool:
        with self.transaction() as conn:
            updated = conn.execute(
                """UPDATE agent_run_events SET processed_at=?,claimed_by=NULL,claim_expires_at=NULL
                   WHERE event_id=? AND claimed_by=? AND processed_at IS NULL""",
                (utc_now(), event_id, worker_id),
            )
        return updated.rowcount == 1

    def fail_event(
        self,
        event_id: str,
        *,
        worker_id: str,
        error: str,
        max_retries: int = 8,
    ) -> bool:
        now = datetime.now(timezone.utc)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT retry_count FROM agent_run_events WHERE event_id=? AND claimed_by=?",
                (event_id, worker_id),
            ).fetchone()
            if row is None:
                return False
            retries = int(row["retry_count"]) + 1
            dead = now.isoformat() if retries >= max_retries else None
            delay = min(300, 2 ** min(retries, 8))
            updated = conn.execute(
                """UPDATE agent_run_events SET retry_count=?,last_error=?,available_at=?,
                    dead_letter_at=?,claimed_by=NULL,claim_expires_at=NULL
                   WHERE event_id=? AND claimed_by=?""",
                (
                    retries,
                    error[:2000],
                    (now + timedelta(seconds=delay)).isoformat(),
                    dead,
                    event_id,
                    worker_id,
                ),
            )
        if updated.rowcount == 1 and dead is not None:
            from agents.hitl.metrics import OUTBOX_DEAD_LETTERS

            OUTBOX_DEAD_LETTERS.inc()
        return updated.rowcount == 1

    def _append_event(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        event_key: str,
        event_type: str,
        payload: dict[str, Any],
        public_payload: dict[str, Any],
        gate_id: str | None = None,
        execution_id: str | None = None,
    ) -> dict[str, Any]:
        duplicate = conn.execute("SELECT * FROM agent_run_events WHERE event_key=?", (event_key,)).fetchone()
        if duplicate is not None:
            return self._dict(duplicate)  # type: ignore[return-value]
        run = conn.execute("SELECT next_event_seq FROM agent_runs WHERE run_id=?", (run_id,)).fetchone()
        if run is None:
            raise NotFoundError("run not found for event")
        seq = int(run["next_event_seq"])
        event_id = new_id("event")
        now = utc_now()
        payload_json = canonical_json(payload)
        public_payload_json = canonical_json(public_payload)
        public_limit = int(os.getenv("HITL_PUBLIC_EVENT_MAX_BYTES", "65536"))
        if len(public_payload_json.encode("utf-8")) > public_limit:
            raise ValueError("public HITL event payload exceeds configured limit")
        conn.execute(
            """INSERT INTO agent_run_events(
                event_id,event_key,run_id,event_seq,gate_id,execution_id,event_type,payload_json,
                public_payload_json,created_at,available_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event_id,
                event_key,
                run_id,
                seq,
                gate_id,
                execution_id,
                event_type,
                payload_json,
                public_payload_json,
                now,
                now,
            ),
        )
        conn.execute("UPDATE agent_runs SET next_event_seq=next_event_seq+1 WHERE run_id=?", (run_id,))
        return {"event_id": event_id, "event_seq": seq, "event_type": event_type}
