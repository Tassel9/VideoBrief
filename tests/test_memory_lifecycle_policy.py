from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from evaluation.memory_lifecycle_runner import InMemoryVectorCollection
from memory.agent_memory import AgentMemoryStore
from memory.config import MemoryConfig
from memory.eviction_policy import EvictionConfig, EvictionPolicy
from memory.maintenance import MemoryMaintenanceWorker


def _policy(collection: InMemoryVectorCollection) -> EvictionPolicy:
    return EvictionPolicy(
        config=EvictionConfig(importance_threshold=0.8, evicted_retention_days=30),
        episodic_collection=InMemoryVectorCollection(),
        profile_collection=InMemoryVectorCollection(),
        agent_memory_store=AgentMemoryStore(collection=collection),
    )


@pytest.mark.asyncio
async def test_ttl_soft_eviction_respects_all_protection_flags():
    collection = InMemoryVectorCollection()
    past = (datetime.now() - timedelta(days=1)).isoformat()
    for memory_id, metadata in {
        "ordinary": {"importance": 0.2},
        "important": {"importance": 0.9},
        "manual": {"importance": 0.2, "manual_confirmed": True},
        "legal": {"importance": 0.2, "legal_hold": True},
    }.items():
        collection.add(
            ids=[memory_id],
            documents=[f"memory {memory_id}"],
            metadatas=[{
                "memory_id": memory_id,
                "tenant_id": "tenant-a",
                "user_id": "user-1",
                "status": "active",
                "is_deleted": "false",
                "is_deprecated": "false",
                "evicted_at": "",
                "expires_at": past,
                **metadata,
            }],
        )

    result = await _policy(collection).evict_by_ttl()

    assert result["agent_memory"] == 1
    assert collection.records["ordinary"]["metadata"]["status"] == "soft_deleted"
    for memory_id in ("important", "manual", "legal"):
        assert collection.records[memory_id]["metadata"]["status"] == "active"


@pytest.mark.asyncio
async def test_hard_delete_is_delayed_and_rechecks_protection():
    collection = InMemoryVectorCollection()
    old = (datetime.now() - timedelta(days=31)).isoformat()
    recent = (datetime.now() - timedelta(days=2)).isoformat()
    for memory_id, evicted_at, legal_hold in (
        ("old-deletable", old, False),
        ("recent-retained", recent, False),
        ("old-legal-hold", old, True),
    ):
        collection.add(
            ids=[memory_id],
            documents=[memory_id],
            metadatas=[{
                "memory_id": memory_id,
                "tenant_id": "tenant-a",
                "user_id": "user-1",
                "status": "soft_deleted",
                "evicted_at": evicted_at,
                "importance": 0.2,
                "legal_hold": legal_hold,
            }],
        )

    deleted = await _policy(collection).cleanup_expired()

    assert deleted == 1
    assert set(collection.records) == {"recent-retained", "old-legal-hold"}


@pytest.mark.asyncio
async def test_maintenance_worker_uses_manager_eviction_cycle():
    calls = 0

    async def run_eviction_cycle():
        nonlocal calls
        calls += 1
        return {"ttl": 1, "lru": 0, "cleanup": 0}

    manager = SimpleNamespace(run_eviction_cycle=run_eviction_cycle, _redis=None)
    worker = MemoryMaintenanceWorker(
        manager,
        config=MemoryConfig(maintenance_interval_minutes=60),
    )

    assert await worker.run_once() == {"ttl": 1, "lru": 0, "cleanup": 0}
    assert calls == 1
