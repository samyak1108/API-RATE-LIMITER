from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app import config, limiter
from app.main import app

client = TestClient(app)


def setup_function():
    limiter.db = None
    limiter.buckets.clear()


def test_blocks_after_limit():
    for _ in range(5):
        assert client.get("/").status_code == 200
    response = client.get("/")
    assert response.status_code == 429
    assert "Retry-After" in response.headers


def test_blocks_after_limit_when_redis_is_unavailable():
    class UnavailableRedis:
        async def eval(self, *args):
            raise RedisError("Redis unavailable")

    limiter.db = UnavailableRedis()
    for _ in range(5):
        assert client.get("/").status_code == 200
    response = client.get("/")
    assert response.status_code == 429


def test_api_key_has_its_own_limit():
    config.API_KEYS["test"] = "free"
    for _ in range(6):
        client.get("/")
    assert client.get("/", headers={"X-API-Key": "test"}).status_code == 200


def test_health_is_not_limited():
    for _ in range(30):
        assert client.get("/health").status_code == 200
