"""Additive, checksum-guarded coordination migrations."""

from __future__ import annotations

import hashlib
import sqlite3

from agents.coordination.types import utc_now

COORDINATION_SCHEMA_VERSION = 1

COORDINATION_SCHEMA_V1 = r"""
CREATE TABLE IF NOT EXISTS agent_run_goal_versions (
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    goal_version INTEGER NOT NULL CHECK(goal_version > 0),
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    goal_json TEXT NOT NULL,
    goal_hash TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, goal_version)
);

CREATE TABLE IF NOT EXISTS agent_work_items (
    work_item_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT,
    workspace_id TEXT,
    parent_work_item_id TEXT,
    goal_version INTEGER NOT NULL CHECK(goal_version > 0),
    creation_key TEXT NOT NULL,
    goal_json TEXT NOT NULL,
    acceptance_criteria_json TEXT NOT NULL,
    required_capabilities_json TEXT NOT NULL,
    required_artifacts_json TEXT NOT NULL,
    required_evidence_refs_json TEXT NOT NULL,
    output_schema_ref TEXT,
    side_effect_class TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    deadline_at TEXT,
    status TEXT NOT NULL,
    wait_reason TEXT,
    priority INTEGER NOT NULL CHECK(priority >= 0),
    required INTEGER NOT NULL DEFAULT 1 CHECK(required IN (0,1)),
    replacement_satisfied INTEGER NOT NULL DEFAULT 0 CHECK(replacement_satisfied IN (0,1)),
    owner_agent_id TEXT,
    owner_agent_version TEXT,
    routing_policy_version TEXT,
    registry_snapshot_hash TEXT,
    lease_epoch INTEGER NOT NULL DEFAULT 0 CHECK(lease_epoch >= 0),
    lease_expires_at TEXT,
    heartbeat_at TEXT,
    attempt INTEGER NOT NULL DEFAULT 0 CHECK(attempt >= 0),
    max_attempts INTEGER NOT NULL CHECK(max_attempts > 0),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, creation_key)
);
CREATE INDEX IF NOT EXISTS ix_coord_work_claim
    ON agent_work_items(tenant_id, run_id, status, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS ix_coord_work_lease
    ON agent_work_items(status, lease_expires_at);

CREATE TABLE IF NOT EXISTS agent_claim_declines (
    decision_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    work_item_id TEXT NOT NULL REFERENCES agent_work_items(work_item_id),
    agent_id TEXT NOT NULL,
    agent_version TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    reason_text TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_progress_ledger (
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    ledger_version INTEGER NOT NULL CHECK(ledger_version > 0),
    goal_version INTEGER NOT NULL CHECK(goal_version > 0),
    trigger_event_seq INTEGER,
    decision_key TEXT NOT NULL,
    coordinator_id TEXT NOT NULL,
    coordinator_version TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    progress_json TEXT NOT NULL,
    progress_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, ledger_version),
    UNIQUE(run_id, decision_key)
);

CREATE TABLE IF NOT EXISTS agent_review_policy_snapshots (
    policy_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    policy_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(policy_version, policy_hash)
);

CREATE TABLE IF NOT EXISTS agent_registry_snapshots (
    snapshot_hash TEXT PRIMARY KEY,
    registry_version TEXT NOT NULL,
    registry_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_artifact_revisions (
    artifact_id TEXT PRIMARY KEY,
    artifact_series_id TEXT NOT NULL,
    artifact_version INTEGER NOT NULL CHECK(artifact_version > 0),
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    work_item_id TEXT NOT NULL REFERENCES agent_work_items(work_item_id),
    storage_artifact_id TEXT NOT NULL REFERENCES agent_run_artifacts(artifact_id),
    artifact_type TEXT NOT NULL,
    media_type TEXT NOT NULL,
    owner_agent_id TEXT NOT NULL,
    owner_agent_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL CHECK(schema_version > 0),
    content_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    review_policy_version TEXT NOT NULL,
    review_policy_hash TEXT NOT NULL,
    revision_state TEXT NOT NULL,
    review_state TEXT NOT NULL,
    adoption_state TEXT NOT NULL,
    supersedes_artifact_id TEXT,
    selected_for_final INTEGER NOT NULL DEFAULT 0 CHECK(selected_for_final IN (0,1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, artifact_series_id, artifact_version)
);
CREATE INDEX IF NOT EXISTS ix_coord_artifact_review
    ON agent_artifact_revisions(run_id, review_state, adoption_state);

CREATE TABLE IF NOT EXISTS agent_evidence_refs (
    evidence_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    locator_json TEXT NOT NULL,
    trust_level TEXT NOT NULL,
    data_classification TEXT NOT NULL,
    retrieval_trace_id TEXT,
    captured_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS agent_artifact_evidence_refs (
    artifact_id TEXT NOT NULL REFERENCES agent_artifact_revisions(artifact_id),
    evidence_id TEXT NOT NULL REFERENCES agent_evidence_refs(evidence_id),
    claim_ref TEXT,
    PRIMARY KEY(artifact_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS agent_review_decisions (
    review_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    work_item_id TEXT NOT NULL REFERENCES agent_work_items(work_item_id),
    artifact_id TEXT NOT NULL REFERENCES agent_artifact_revisions(artifact_id),
    artifact_version INTEGER NOT NULL CHECK(artifact_version > 0),
    reviewer_id TEXT NOT NULL,
    reviewer_version TEXT NOT NULL,
    decision_key TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_coord_reviews_artifact
    ON agent_review_decisions(artifact_id, artifact_version, created_at);

CREATE TABLE IF NOT EXISTS agent_event_deliveries (
    event_id TEXT NOT NULL REFERENCES agent_run_events(event_id),
    consumer_group TEXT NOT NULL,
    handler_version TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 1 CHECK(required IN (0,1)),
    status TEXT NOT NULL,
    claimed_by TEXT,
    claim_epoch INTEGER NOT NULL DEFAULT 0 CHECK(claim_epoch >= 0),
    claim_expires_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
    available_at TEXT NOT NULL,
    processed_at TEXT,
    last_error TEXT,
    dead_letter_at TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY(event_id, consumer_group)
);
CREATE INDEX IF NOT EXISTS ix_coord_delivery_claim
    ON agent_event_deliveries(consumer_group, status, available_at, claim_expires_at);
"""


def apply_coordination_migrations(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS docflow_schema_migrations(
            component TEXT NOT NULL,
            version INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            applied_at TEXT NOT NULL,
            PRIMARY KEY(component,version)
        )"""
    )
    checksum = hashlib.sha256(COORDINATION_SCHEMA_V1.encode("utf-8")).hexdigest()
    applied = conn.execute(
        "SELECT checksum FROM docflow_schema_migrations WHERE component='coordination' AND version=?",
        (COORDINATION_SCHEMA_VERSION,),
    ).fetchone()
    if applied is not None and applied["checksum"] != checksum:
        raise RuntimeError("coordination migration checksum drift detected")
    conn.executescript(COORDINATION_SCHEMA_V1)
    conn.execute(
        """INSERT OR IGNORE INTO docflow_schema_migrations(component,version,checksum,applied_at)
           VALUES('coordination',?,?,?)""",
        (COORDINATION_SCHEMA_VERSION, checksum, utc_now()),
    )
