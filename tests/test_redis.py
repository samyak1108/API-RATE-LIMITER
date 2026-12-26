"""Runs only when REDIS_TEST_URL is set, e.g. redis://localhost:6379"""
import asyncio
import os
import uuid

import pytest
import redis.asyncio as redis

from app import config, limiter

URL = os.getenv("REDIS_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="REDIS_TEST_URL not set")


def run_with_redis(test):
    async def wrapper():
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
        await limiter.db.delete(key)
    run_with_redis(test)


def test_concurrent_requests_never_exceed_capacity():
    async def test():
        key = f"test:{uuid.uuid4()}"
        results = await asyncio.gather(
            *[limiter.take_token(key, 5, 0.0001) for _ in range(100)])
        assert sum(r[0] for r in results) == 5
        await limiter.db.delete(key)
    run_with_redis(test)


def test_stats_series_counts_decisions():
    async def test():
        before = [sum(x) for x in await limiter.series()]
        key = f"test:{uuid.uuid4()}"
        for _ in range(7):
            await limiter.take_token(key, 5, 0.0001)
        after = [sum(x) for x in await limiter.series()]
        assert after[0] - before[0] == 5
        assert after[1] - before[1] == 2
        await limiter.db.delete(key)
    run_with_redis(test)


def test_client_counts_are_recorded():
    async def test():
        label = f"t{uuid.uuid4().hex[:7]}"
        key = f"test:{uuid.uuid4()}"
        for _ in range(7):
            await limiter.take_token(key, 5, 0.0001, client=label, plan="anonymous", route="/")
        counts = await limiter.client_counts(10)
        assert counts[f"a|anonymous|{label}|/"] == 5
        assert counts[f"b|anonymous|{label}|/"] == 2
        await limiter.db.delete(key)
    run_with_redis(test)


def test_insights_store_helpers_work_on_redis():
    from app import insights

    async def test():
        key = f"test:{uuid.uuid4()}"
        assert await insights.kv_add(key, 30) is True
        assert await insights.kv_add(key, 30) is False  # lock already held
        await insights.kv_delete(key)
        assert await insights.kv_get(key) is None
        await insights.kv_set(key, {"text": "hi"}, 30)
        assert await insights.kv_get(key) == {"text": "hi"}
        n = f"test:{uuid.uuid4()}"
        assert await insights.kv_incr(n, 30) == 1
        assert await insights.kv_incr(n, 30) == 2
        await limiter.db.delete(key, n)
    run_with_redis(test)


def with_algorithm(name, test):
    async def wrapped():
        config.ALGORITHM = name
        try:
            await test()
        finally:
            config.ALGORITHM = "token_bucket"
    return wrapped


def test_sliding_window_blocks_after_limit_on_redis():
    async def test():
        key = f"test:{uuid.uuid4()}"
        results = [await limiter.take_token(key, 5, 0.0001) for _ in range(7)]
        assert [r[0] for r in results] == [True] * 5 + [False] * 2
        assert [r[1] for r in results[:5]] == [4, 3, 2, 1, 0]
        assert results[5][2] >= 1
        await limiter.db.delete("sw:" + key)
    run_with_redis(with_algorithm("sliding_window", test))


def test_sliding_window_concurrent_requests_never_exceed_the_limit():
    async def test():
        key = f"test:{uuid.uuid4()}"
        results = await asyncio.gather(*[limiter.take_token(key, 5, 0.0001) for _ in range(100)])
        assert sum(r[0] for r in results) == 5
        await limiter.db.delete("sw:" + key)
    run_with_redis(with_algorithm("sliding_window", test))


def test_sliding_window_frees_slots_as_old_requests_age_out():
    async def test():
        key = f"test:{uuid.uuid4()}"
        assert [(await limiter.take_token(key, 2, 2))[0] for _ in range(3)] == [True, True, False]
        await asyncio.sleep(1.2)  # the window is 1 second
        assert (await limiter.take_token(key, 2, 2))[0] is True
        await limiter.db.delete("sw:" + key)
    run_with_redis(with_algorithm("sliding_window", test))
