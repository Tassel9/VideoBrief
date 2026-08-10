import json
import sqlite3
from pathlib import Path

import pytest

from agents.hitl.checkpoint_codec import (
    CheckpointCodec,
    CheckpointIntegrityError,
    CheckpointTooLargeError,
    scrub_secrets,
)
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import GateType, RunStatus, VersionConflictError, new_id


@pytest.fixture
def encryption(monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID", "test-v1")


def test_checkpoint_codec_scrubs_secrets_encrypts_and_binds_aad(encryption):
    codec = CheckpointCodec(require_encryption=True)
    state = {
        "authorization": "Bearer super-secret",
        "nested": {"api_key": "secret", "safe": "value"},
        "reasoning_content": "hidden chain of thought",
        "definitions": {"model_version": "m1"},
    }
    encoded, digest, key_id, size = codec.encode(
        state,
        tenant_id="tenant-a",
        run_id="run-a",
        object_type="checkpoint",
        object_id="checkpoint-a",
        version=1,
        sensitive=True,
    )
    assert "super-secret" not in encoded
    assert "hidden chain of thought" not in encoded
    assert key_id == "test-v1"
    assert size > 0
    decoded = codec.decode(
        encoded,
        expected_hash=digest,
        tenant_id="tenant-a",
        run_id="run-a",
        object_type="checkpoint",
        object_id="checkpoint-a",
        version=1,
        expected_definitions={"model_version": "m1"},
    )
    assert decoded["authorization"] == "[REDACTED]"
    assert decoded["nested"] == {"api_key": "[REDACTED]", "safe": "value"}
    with pytest.raises(CheckpointIntegrityError):
        codec.decode(
            encoded,
            expected_hash=digest,
            tenant_id="tenant-b",
            run_id="run-a",
            object_type="checkpoint",
            object_id="checkpoint-a",
            version=1,
        )


def test_checkpoint_size_limit(encryption):
    codec = CheckpointCodec(max_bytes=64, require_encryption=True)
    with pytest.raises(CheckpointTooLargeError):
        codec.encode(
            {"message": "x" * 100},
            tenant_id="t",
            run_id="r",
            object_type="checkpoint",
            object_id="c",
            version=1,
        )


def test_run_and_checkpoint_versions_are_separate_cas(tmp_path, encryption):
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    run = store.create_run(tenant_id="t", user_id="u", request_id="req", entrypoint="test")
    run = store.transition_run(run["run_id"], expected_run_version=1, target=RunStatus.RUNNING)
    assert run["run_version"] == 2
    codec = CheckpointCodec(require_encryption=True)
    checkpoint_id = new_id("checkpoint")
    encoded, digest, key_id, size = codec.encode(
        {"messages": []},
        tenant_id="t",
        run_id=run["run_id"],
        object_type="checkpoint",
        object_id=checkpoint_id,
        version=1,
    )
    checkpoint = store.create_checkpoint(
        run_id=run["run_id"],
        execution_id=new_id("execution"),
        boundary_type="before_action",
        state_json=encoded,
        state_hash=digest,
        encryption_key_id=key_id,
        schema_version=1,
        size_bytes=size,
        checkpoint_id=checkpoint_id,
    )
    assert checkpoint["version"] == 1
    assert checkpoint["run_version"] == 2
    with pytest.raises(VersionConflictError):
        store.transition_run(run["run_id"], expected_run_version=1, target=RunStatus.WAITING_HUMAN)


def test_interruption_checkpoint_and_all_gates_roll_back_atomically(tmp_path, encryption):
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    run = store.create_run(tenant_id="t", user_id="u", request_id="req", entrypoint="test")
    run = store.transition_run(run["run_id"], expected_run_version=1, target=RunStatus.RUNNING)
    duplicate_gate_id = new_id("gate")
    gate = {
        "gate_id": duplicate_gate_id,
        "tenant_id": "t",
        "user_id": "u",
        "gate_type": GateType.TOOL_APPROVAL.value,
        "canonical_payload_hash": "payload-hash",
        "subject_type": "tool_call",
        "subject_id": "call-1",
        "subject_hash": "subject-hash",
        "original_payload_json": "{}",
        "public_payload": {},
        "risk_snapshot": {},
        "reviewer_policy": {},
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    with pytest.raises(sqlite3.IntegrityError):
        store.create_interruption_atomic(
            run_id=run["run_id"],
            execution_id=new_id("execution"),
            boundary_type="before_action",
            checkpoint_id=new_id("checkpoint"),
            checkpoint_version=1,
            state_json="{}",
            state_hash="state-hash",
            encryption_key_id=None,
            schema_version=1,
            size_bytes=2,
            definitions=None,
            gates=[gate, dict(gate)],
        )
    assert store.latest_checkpoint(run["run_id"]) is None
    unchanged = store.get_run(run["run_id"])
    assert unchanged["status"] == RunStatus.RUNNING.value
    assert unchanged["next_checkpoint_version"] == 1
