"""Background coordinator for policy-owned memory maintenance."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Dict, Optional

from memory.config import MemoryConfig

logger = logging.getLogger(__name__)


class MemoryMaintenanceWorker:
    LOCK_KEY = "memory:maintenance:lock"

    def __init__(
        self,
        memory_manager: Any,
        *,
        config: Optional[MemoryConfig] = None,
        redis_client: Any = None,
    ) -> None:
        self._memory_manager = memory_manager
        self._config = config or getattr(memory_manager, "config", None) or MemoryConfig.from_env()
        self._redis = redis_client or getattr(memory_manager, "_redis", None)
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._local_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="memory-maintenance")

    async def stop(self) -> None:
        self._stop.set()
        if not self._task:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def run_once(self) -> Dict[str, int]:
        async with self._local_lock:
            token = uuid.uuid4().hex
            if not self._acquire_distributed_lock(token):
                return {"ttl": 0, "lru": 0, "cleanup": 0}
            try:
                return await self._memory_manager.run_eviction_cycle()
            finally:
                self._release_distributed_lock(token)

    async def _run(self) -> None:
        interval = max(1, int(self._config.maintenance_interval_minutes)) * 60
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("memory maintenance cycle failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    def _acquire_distributed_lock(self, token: str) -> bool:
        if self._redis is None or not hasattr(self._redis, "set"):
            return True
        try:
            ttl_seconds = max(60, int(self._config.maintenance_interval_minutes) * 60)
            return bool(self._redis.set(self.LOCK_KEY, token, nx=True, ex=ttl_seconds))
        except Exception as ex:
            logger.warning("memory maintenance distributed lock unavailable: %s", ex)
            return True

    def _release_distributed_lock(self, token: str) -> None:
        if self._redis is None or not hasattr(self._redis, "get"):
            return
        try:
            if hasattr(self._redis, "eval"):
                self._redis.eval(
                    "if redis.call('get', KEYS[1]) == ARGV[1] "
                    "then return redis.call('del', KEYS[1]) else return 0 end",
                    1,
                    self.LOCK_KEY,
                    token,
                )
                return
            if self._redis.get(self.LOCK_KEY) == token:
                self._redis.delete(self.LOCK_KEY)
        except Exception as ex:
            logger.debug("memory maintenance lock release skipped: %s", ex)
