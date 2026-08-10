from __future__ import annotations

import asyncio
import hashlib
from typing import Any


class RedisTokenBucket:
    """Atomic distributed token bucket using Redis server time."""

    CONSUME_SCRIPT = """
        local now_parts = redis.call('TIME')
        local now_ms = (tonumber(now_parts[1]) * 1000) + math.floor(tonumber(now_parts[2]) / 1000)
        local capacity = tonumber(ARGV[1])
        local refill_per_ms = tonumber(ARGV[2])
        local requested = tonumber(ARGV[3])
        local ttl_ms = tonumber(ARGV[4])
        local values = redis.call('HMGET', KEYS[1], 'tokens', 'updated_ms')
        local tokens = tonumber(values[1])
        local updated_ms = tonumber(values[2])
        if tokens == nil then tokens = capacity end
        if updated_ms == nil then updated_ms = now_ms end
        tokens = math.min(capacity, tokens + math.max(0, now_ms - updated_ms) * refill_per_ms)
        local allowed = 0
        local retry_ms = 0
        if requested <= tokens then
            tokens = tokens - requested
            allowed = 1
        elseif refill_per_ms > 0 then
            retry_ms = math.ceil((requested - tokens) / refill_per_ms)
        else
            retry_ms = ttl_ms
        end
        redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated_ms', now_ms)
        redis.call('PEXPIRE', KEYS[1], ttl_ms)
        return {allowed, tostring(tokens), retry_ms}
    """

    def __init__(self, client: Any, *, namespace: str = "videobrief:tenant-limits") -> None:
        self.client = client
        self.namespace = namespace.strip(":") or "videobrief:tenant-limits"

    @classmethod
    def from_url(cls, url: str, *, namespace: str = "videobrief:tenant-limits") -> "RedisTokenBucket":
        from redis.asyncio import Redis

        return cls(Redis.from_url(url, decode_responses=True), namespace=namespace)

    async def consume(
        self,
        key: str,
        *,
        capacity: int,
        amount: int = 1,
        refill_period_seconds: float = 60.0,
        timeout_seconds: float = 0.0,
    ) -> bool:
        if capacity <= 0:
            return True
        if amount <= 0:
            return True
        if amount > capacity:
            return False
        refill_per_ms = capacity / max(float(refill_period_seconds) * 1000.0, 1.0)
        ttl_ms = max(int(refill_period_seconds * 2000), 1000)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(float(timeout_seconds), 0.0)
        redis_key = self._key(key)
        while True:
            result = await self.client.eval(
                self.CONSUME_SCRIPT,
                1,
                redis_key,
                capacity,
                refill_per_ms,
                amount,
                ttl_ms,
            )
            allowed = bool(int(result[0]))
            if allowed:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            retry_seconds = max(float(result[2]) / 1000.0, 0.01)
            await asyncio.sleep(min(retry_seconds, remaining, 0.25))

    def _key(self, key: str) -> str:
        digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
        return f"{self.namespace}:{digest}"
