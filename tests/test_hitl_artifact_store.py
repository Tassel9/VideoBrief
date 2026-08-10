from __future__ import annotations

import pytest

from agents.hitl.artifact_store import HITLArtifactStore
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import AuthorizationError


def test_encrypted_artifact_uses_opaque_reference_and_enforces_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_DATA_ENCRYPTION_KEY", "test-key-that-is-deliberately-32b")
    store = HITLStore(str(tmp_path / "hitl.sqlite3"))
    run = store.create_run(tenant_id="tenant-a", user_id="owner", request_id="req", entrypoint="test")
    artifacts = HITLArtifactStore(store, str(tmp_path / "artifacts"))
    reference = artifacts.put_json(
        {"content": "durable result"},
        tenant_id="tenant-a",
        user_id="owner",
        run_id=run["run_id"],
        artifact_type="run_result",
    )
    assert reference.startswith("artifact:artifact_")
    artifact_id = reference.removeprefix("artifact:")
    record = store.get_artifact(artifact_id, tenant_id="tenant-a")
    assert not record["storage_key"].startswith(str(tmp_path))
    raw = (tmp_path / "artifacts" / record["storage_key"]).read_text(encoding="utf-8")
    assert "durable result" not in raw
    assert artifacts.get_json(reference, tenant_id="tenant-a", user_id="owner") == {
        "content": "durable result"
    }
    with pytest.raises(AuthorizationError):
        artifacts.get_json(reference, tenant_id="tenant-a", user_id="other")
