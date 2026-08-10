"""Relational outbox dispatcher with process-local wakeups.

Production uses MySQL; the historical ``sqlite_store`` module name remains a
compatibility import while hermetic tests may select the SQLite adapter.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from agents.coordination.sqlite_store import CoordinationStore

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[Any] | Any]
ACKED_IN_HANDLER = object()


class CoordinationRuntime:
    def __init__(
        self,
        store: CoordinationStore,
        *,
        worker_id: str | None = None,
        lease_seconds: int = 30,
        poll_seconds: float = 0.5,
        max_retries: int = 5,
    ):
        self.store = store
        self.worker_id = worker_id or f"coordination-{os.getpid()}"
        self.lease_seconds = lease_seconds
        self.poll_seconds = max(poll_seconds, 0.05)
        self.max_retries = max(max_retries, 1)
        self._handlers: dict[str, dict[str, Handler]] = defaultdict(dict)
        self._wakeup = asyncio.Event()
        self._tasks: dict[str, asyncio.Task] = {}
        self._stopping = False

    def register_handler(
        self,
        consumer_group: str,
        event_type: str,
        handler: Handler,
    ) -> None:
        existing = self._handlers[consumer_group].get(event_type)
        if existing is not None and existing is not handler:
            raise ValueError(f"handler already registered: {consumer_group}:{event_type}")
        self._handlers[consumer_group][event_type] = handler

    def notify(self) -> None:
        self._wakeup.set()

    async def start(self) -> None:
        self._stopping = False
        for consumer_group in self._handlers:
            if consumer_group not in self._tasks:
                self._tasks[consumer_group] = asyncio.create_task(
                    self._run_group(consumer_group), name=f"coordination-{consumer_group}"
                )

    async def stop(self) -> None:
        self._stopping = True
        self._wakeup.set()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def _run_group(self, consumer_group: str) -> None:
        while not self._stopping:
            try:
                processed = await self.dispatch_pending(consumer_group)
                if processed:
                    continue
                self._wakeup.clear()
                try:
                    await asyncio.wait_for(self._wakeup.wait(), timeout=self.poll_seconds)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("coordination event loop failed for %s", consumer_group)
                await asyncio.sleep(self.poll_seconds)

    async def dispatch_pending(self, consumer_group: str, *, limit: int = 50) -> int:
        deliveries = self.store.claim_deliveries(
            consumer_group=consumer_group,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
            limit=limit,
        )
        for delivery in deliveries:
            handler = self._handlers.get(consumer_group, {}).get(delivery["event_type"])
            if handler is None:
                self.store.nack_delivery(
                    delivery["event_id"],
                    consumer_group,
                    delivery["claim_epoch"],
                    delivery["version"],
                    worker_id=self.worker_id,
                    error=f"no handler for {delivery['event_type']}",
                    max_retries=self.max_retries,
                )
                continue
            try:
                result = handler(delivery)
                if inspect.isawaitable(result):
                    result = await result
                if result is not ACKED_IN_HANDLER:
                    self.store.ack_delivery(
                        delivery["event_id"],
                        consumer_group,
                        delivery["claim_epoch"],
                        delivery["version"],
                        worker_id=self.worker_id,
                    )
            except Exception as exc:
                logger.warning(
                    "coordination handler failed group=%s event=%s: %s",
                    consumer_group,
                    delivery["event_type"],
                    exc,
                )
                self.store.nack_delivery(
                    delivery["event_id"],
                    consumer_group,
                    delivery["claim_epoch"],
                    delivery["version"],
                    worker_id=self.worker_id,
                    error=str(exc),
                    max_retries=self.max_retries,
                    retry_delay_seconds=min(2 ** int(delivery.get("retry_count", 0)), 60),
                )
        return len(deliveries)

    def replay_delivery(
        self,
        run_id: str,
        consumer_group: str,
        after_seq: int = 0,
        *,
        handler_version: str = "v1",
        required: bool = True,
    ) -> int:
        count = self.store.replay_delivery(
            run_id=run_id,
            consumer_group=consumer_group,
            after_seq=after_seq,
            handler_version=handler_version,
            required=required,
        )
        self.notify()
        return count
