import pytest

import io

from core.media_coordination import (
    InMemoryMediaTaskCoordinator,
    RedisMediaTaskCoordinator,
    media_digests,
    media_stream_digests,
    scoped_media_key,
)


def test_media_digests_and_scope_are_deterministic_and_isolated():
    first = media_digests(b"video")
    second = media_digests(b"video")
    assert first == second
    assert len(first.sha256) == 64
    assert len(first.md5) == 32
    assert scoped_media_key(tenant_id="t1", user_id="u1", md5=first.md5, pipeline_version="v1") != scoped_media_key(
        tenant_id="t2", user_id="u1", md5=first.md5, pipeline_version="v1"
    )


def test_stream_digest_is_bounded_and_restores_position():
    stream = io.BytesIO(b"video")
    stream.seek(2)
    digests, size = media_stream_digests(stream, max_bytes=10)
    assert size == 5
    assert digests == media_digests(b"video")
    assert stream.tell() == 2
    with pytest.raises(ValueError):
        media_stream_digests(stream, max_bytes=4)


@pytest.mark.asyncio
async def test_in_memory_coordinator_reserves_by_owner_and_remembers_task():
    coordinator = InMemoryMediaTaskCoordinator()
    assert await coordinator.reserve("key", "owner-a", ttl_seconds=10)
    assert not await coordinator.reserve("key", "owner-b", ttl_seconds=10)
    await coordinator.release("key", "owner-b")
    assert not await coordinator.reserve("key", "owner-b", ttl_seconds=10)
    await coordinator.remember_task("key", "task-1")
    assert await coordinator.get_task("key") == "task-1"
    await coordinator.publish_task({"task_id": "task-1", "stage": "indexing", "progress": 0.8})
    hot_task = await coordinator.get_hot_task("task-1")
    assert hot_task == {"task_id": "task-1", "stage": "indexing", "progress": 0.8}
    await coordinator.release("key", "owner-a")
    assert await coordinator.reserve("key", "owner-b", ttl_seconds=10)


@pytest.mark.asyncio
async def test_redis_coordinator_caches_and_publishes_hot_task_state():
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.published = []

        async def set(self, key, value, **kwargs):
            self.values[key] = value
            return True

        async def get(self, key):
            return self.values.get(key)

        async def publish(self, channel, payload):
            self.published.append((channel, payload))

    client = FakeRedis()
    coordinator = RedisMediaTaskCoordinator(client, namespace="test:media")
    await coordinator.publish_task({"task_id": "task-7", "status": "processing", "progress": 0.4})

    assert await coordinator.get_hot_task("task-7") == {
        "task_id": "task-7",
        "status": "processing",
        "progress": 0.4,
    }
    assert client.published[0][0] == "test:media:events:task-7"
