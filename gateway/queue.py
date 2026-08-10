from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Awaitable, Callable, Dict, TypeVar

T = TypeVar("T")


class SessionQueue:
    """Serialize work per session while allowing different sessions to run."""

    def __init__(self) -> None:
        self._locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def run(self, session_id: str, work: Callable[[], Awaitable[T]]) -> T:
        lock = self._locks[session_id]
        async with lock:
            return await work()
