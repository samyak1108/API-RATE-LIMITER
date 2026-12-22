"""Runs only when REDIS_TEST_URL is set, e.g. redis://localhost:6379"""
import asyncio
import os
import uuid

import pytest
import redis.asyncio as redis

from app import limiter

URL = os.getenv("REDIS_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="REDIS_TEST_URL not set")


def run_with_redis(test):
    async def wrapper():
        assert URL is not None
        client = redis.from_url(URL)
        limiter.db = client
        try:
            await test()
        finally:
            limiter.db = None
            await client.aclose()
    asyncio.run(wrapper())


def test_redis_blocks_after_capacity():
    async def test():
        key = f"test:{uuid.uuid4()}"
        results = [(await limiter.take_token(key, 5, 0.0001))[0] for _ in range(7)]
        assert results == [True] * 5 + [False] * 2
        assert limiter.db is not None
        await limiter.db.delete(key)
    run_with_redis(test)


def test_concurrent_requests_never_exceed_capacity():
    async def test():
        key = f"test:{uuid.uuid4()}"
        results = await asyncio.gather(
            *[limiter.take_token(key, 5, 0.0001) for _ in range(100)])
        assert sum(allowed for allowed, _ in results) == 5
        assert limiter.db is not None
        await limiter.db.delete(key)
    run_with_redis(test)


def test_stats_series_counts_decisions():
    async def test():
        before = [sum(x) for x in await limiter.series()] # pyright: ignore[reportAttributeAccessIssue]
        key = f"test:{uuid.uuid4()}"
        for _ in range(7):
            await limiter.take_token(key, 5, 0.0001)
        after = [sum(x) for x in await limiter.series()] # pyright: ignore[reportAttributeAccessIssue]
        assert after[0] - before[0] == 5
        assert after[1] - before[1] == 2
        assert limiter.db is not None
        await limiter.db.delete(key)
    run_with_redis(test)