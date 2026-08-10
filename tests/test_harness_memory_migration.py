from __future__ import annotations

from agents.harness.memory_migration import MemoryMigrationPolicy, MigrationAction
from memory.namespace import collection_name, memory_namespace, redis_key


def test_new_runtime_namespaces_redis_and_chroma(monkeypatch):
    monkeypatch.setenv("DOCFLOW_MEMORY_NAMESPACE", "harness-v9")
    assert memory_namespace() == "harness-v9"
    assert redis_key("wm:u:c") == "harness-v9:wm:u:c"
    assert collection_name("episodic") == "harness-v9__episodic"


def test_unverified_and_runtime_derived_memories_are_rejected():
    policy = MemoryMigrationPolicy()
    rejected = policy.evaluate(
        {"id": "r1", "memory_type": "reflection", "content": "private scratch"},
        source_namespace="old",
        target_namespace="harness-v1",
    )
    assert rejected.action == MigrationAction.REJECT

    incomplete = policy.evaluate(
        {"id": "f1", "memory_type": "verified_fact", "content": "fact"},
        source_namespace="old",
        target_namespace="harness-v1",
    )
    assert incomplete.action == MigrationAction.REJECT
    assert "owner_id" in incomplete.reason


def test_vectors_rebuild_and_verified_record_migrates_with_signed_manifest():
    policy = MemoryMigrationPolicy()
    records = [
        {"id": "v1", "memory_type": "document_vector", "content": [0.1, 0.2]},
        {
            "id": "f1",
            "memory_type": "verified_fact",
            "content": {"answer": 42},
            "owner_id": "u1",
            "scope": "tenant:t1/user:u1",
            "source_ref": "document:doc1#chunk2",
            "schema_version": "1",
            "verification_level": "verified",
            "verified_at": "2026-07-28T00:00:00Z",
        },
    ]
    manifest = policy.build_manifest(
        records,
        source_namespace="old",
        target_namespace="harness-v1",
        schema_version="1",
        approved_by="migration-owner",
    )
    assert [item.action for item in manifest.decisions] == [
        MigrationAction.REBUILD,
        MigrationAction.MIGRATE,
    ]
    assert manifest.to_dict()["action_counts"] == {
        "migrate": 1,
        "rebuild": 1,
        "reject": 0,
    }
    manifest.sign("unit-test-signing-key")
    assert manifest.verify("unit-test-signing-key") is True
    assert manifest.verify("wrong-key") is False
