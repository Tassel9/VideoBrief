from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any, BinaryIO, Dict, Optional, Protocol


@dataclass(frozen=True)
class MediaDigests:
    sha256: str
    md5: str


def media_digests(content: bytes) -> MediaDigests:
    payload = content or b""
    return MediaDigests(
        sha256=hashlib.sha256(payload).hexdigest(),
        # Compatibility dedupe key only; never used for trust or integrity checks.
        md5=hashlib.md5(payload, usedforsecurity=False).hexdigest(),
    )


def media_stream_digests(stream: BinaryIO, *, max_bytes: int) -> tuple[MediaDigests, int]:
    sha256 = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    original_position = stream.tell()
    size = 0
    try:
        stream.seek(0)
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise ValueError("media stream exceeds configured size limit")
            sha256.update(chunk)
            md5.update(chunk)
    finally:
        stream.seek(original_position)
    return MediaDigests(sha256=sha256.hexdigest(), md5=md5.hexdigest()), size


class MediaTaskCoordinator(Protocol):
    async def reserve(self, key: str, owner: str, *, ttl_seconds: int = 120) -> bool:
        ...

    async def release(self, key: str, owner: str) -> None:
        ...

    async def remember_task(self, key: str, task_id: str, *, ttl_seconds: int = 86400) -> None:
        ...

    async def get_task(self, key: str) -> Optional[str]:
        ...

    async def publish_task(self, task: Dict[str, Any], *, ttl_seconds: int = 86400) -> None:
        ...

    async def get_hot_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        ...

    async def close(self) -> None:
        ...


def scoped_media_key(*, tenant_id: str, user_id: str, md5: str, pipeline_version: str) -> str:
    scope = f"{tenant_id}:{user_id}:{md5}:{pipeline_version}"
    return hashlib.sha256(scope.encode("utf-8")).hexdigest()


class InMemoryMediaTaskCoordinator:
    def __init__(self) -> None:
        self._locks: Dict[str, tuple[str, float]] = {}
        self._tasks: Dict[str, tuple[str, float]] = {}
        self._hot_tasks: Dict[str, tuple[Dict[str, Any], float]] = {}
        self._guard = asyncio.Lock()

    async def reserve(self, key: str, owner: str, *, ttl_seconds: int = 120) -> bool:
        now = time.monotonic()
        async with self._guard:
            current = self._locks.get(key)
            if current and current[1] > now and current[0] != owner:
                return False
            self._locks[key] = (owner, now + max(int(ttl_seconds), 1))
            return True

    async def release(self, key: str, owner: str) -> None:
        async with self._guard:
            current = self._locks.get(key)
            if current and current[0] == owner:
                self._locks.pop(key, None)

    async def remember_task(self, key: str, task_id: str, *, ttl_seconds: int = 86400) -> None:
        async with self._guard:
            self._tasks[key] = (task_id, time.monotonic() + max(int(ttl_seconds), 1))

    async def get_task(self, key: str) -> Optional[str]:
        async with self._guard:
            current = self._tasks.get(key)
            if not current or current[1] <= time.monotonic():
                self._tasks.pop(key, None)
                return None
            return current[0]

    async def publish_task(self, task: Dict[str, Any], *, ttl_seconds: int = 86400) -> None:
        task_id = str(task.get("task_id") or "").strip()
        if not task_id:
            return
        async with self._guard:
            self._hot_tasks[task_id] = (
                dict(task),
                time.monotonic() + max(int(ttl_seconds), 1),
            )

    async def get_hot_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        async with self._guard:
            current = self._hot_tasks.get(str(task_id))
            if not current or current[1] <= time.monotonic():
                self._hot_tasks.pop(str(task_id), None)
                return None
            return dict(current[0])

    async def close(self) -> None:
        return None


class RedisMediaTaskCoordinator:
    RELEASE_SCRIPT = """
        if redis.call('get', KEYS[1]) == ARGV[1] then
            return redis.call('del', KEYS[1])
        end
        return 0
    """

    def __init__(self, client: Any, *, namespace: str = "videobrief:media") -> None:
        self.client = client
        self.namespace = namespace.strip(":") or "videobrief:media"

    @classmethod
    def from_url(cls, url: str, *, namespace: str = "videobrief:media") -> "RedisMediaTaskCoordinator":
        from redis.asyncio import Redis

        return cls(Redis.from_url(url, decode_responses=True), namespace=namespace)

    async def reserve(self, key: str, owner: str, *, ttl_seconds: int = 120) -> bool:
        result = await self.client.set(self._lock_key(key), owner, nx=True, ex=max(int(ttl_seconds), 1))
        return bool(result)

    async def release(self, key: str, owner: str) -> None:
        await self.client.eval(self.RELEASE_SCRIPT, 1, self._lock_key(key), owner)

    async def remember_task(self, key: str, task_id: str, *, ttl_seconds: int = 86400) -> None:
        await self.client.set(self._task_key(key), task_id, ex=max(int(ttl_seconds), 1))

    async def get_task(self, key: str) -> Optional[str]:
        value = await self.client.get(self._task_key(key))
        return str(value) if value else None

    async def publish_task(self, task: Dict[str, Any], *, ttl_seconds: int = 86400) -> None:
        task_id = str(task.get("task_id") or "").strip()
        if not task_id:
            return
        payload = json.dumps(task, ensure_ascii=False, default=str)
        await self.client.set(
            self._hot_task_key(task_id),
            payload,
            ex=max(int(ttl_seconds), 1),
        )
        await self.client.publish(self._event_channel(task_id), payload)

    async def get_hot_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        payload = await self.client.get(self._hot_task_key(str(task_id)))
        if not payload:
            return None
        value = json.loads(payload)
        return value if isinstance(value, dict) else None

    async def close(self) -> None:
        close = getattr(self.client, "aclose", None) or getattr(self.client, "close", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result

    def _lock_key(self, key: str) -> str:
        return f"{self.namespace}:lock:{key}"

    def _task_key(self, key: str) -> str:
        return f"{self.namespace}:task:{key}"

    def _hot_task_key(self, task_id: str) -> str:
        return f"{self.namespace}:hot-task:{task_id}"

    def _event_channel(self, task_id: str) -> str:
        return f"{self.namespace}:events:{task_id}"


def media_task_coordinator_from_env() -> MediaTaskCoordinator:
    backend = os.getenv("MEDIA_COORDINATION_BACKEND", "").strip().lower()
    if not backend:
        backend = "redis" if os.getenv("DOCFLOW_ENV", "development").lower() in {"prod", "production"} else "memory"
    if backend == "redis":
        return RedisMediaTaskCoordinator.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            namespace=os.getenv("MEDIA_COORDINATION_NAMESPACE", "videobrief:media"),
        )
    if backend != "memory":
        raise ValueError("MEDIA_COORDINATION_BACKEND must be memory or redis")
    return InMemoryMediaTaskCoordinator()
