import pytest

from core.redis_token_bucket import RedisTokenBucket


class FakeRedis:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def eval(self, *args):
        self.calls.append(args)
        return self.results.pop(0)


@pytest.mark.asyncio
async def test_redis_token_bucket_accepts_atomic_consume():
    client = FakeRedis([[1, "9", 0]])
    limiter = RedisTokenBucket(client)
    assert await limiter.consume("tenant:rpm", capacity=10, amount=1)
    assert client.calls[0][1] == 1
    assert client.calls[0][2].startswith("videobrief:tenant-limits:")


@pytest.mark.asyncio
async def test_redis_token_bucket_fails_when_wait_budget_is_zero():
    limiter = RedisTokenBucket(FakeRedis([[0, "0", 1000]]))
    assert not await limiter.consume("tenant:tpm", capacity=100, amount=20, timeout_seconds=0)


@pytest.mark.asyncio
async def test_redis_token_bucket_rejects_request_larger_than_capacity_without_redis_call():
    client = FakeRedis([])
    limiter = RedisTokenBucket(client)
    assert not await limiter.consume("tenant:tpm", capacity=10, amount=11)
    assert client.calls == []
