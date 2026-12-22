from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app import config, limiter
from app.main import app

client = TestClient(app)


def setup_function():
    limiter.db = None
    limiter.buckets.clear()
    limiter.counts.clear()
    config.TRUSTED_PROXIES = 0
    config.FAIL_MODE = "open"


def test_blocks_after_limit():
    for _ in range(5):
        assert client.get("/").status_code == 200
    response = client.get("/")
    assert response.status_code == 429
    assert "Retry-After" in response.headers


def test_headers_on_allowed_and_blocked_responses():
    ok = client.get("/")
    assert ok.headers["X-RateLimit-Limit"] == "5"
    assert ok.headers["X-RateLimit-Remaining"] == "4"
    assert "Retry-After" not in ok.headers
    for _ in range(4):
        client.get("/")
    blocked = client.get("/")
    assert blocked.status_code == 429
    assert blocked.headers["X-RateLimit-Remaining"] == "0"
    assert int(blocked.headers["Retry-After"]) >= 1


def test_api_key_has_its_own_limit():
    config.API_KEYS["test"] = "free"
    for _ in range(6):
        client.get("/")
    assert client.get("/", headers={"X-API-Key": "test"}).status_code == 200


def test_health_is_not_limited():
    for _ in range(30):
        assert client.get("/health").status_code == 200


def test_spoofed_forwarded_for_does_not_help():
    config.TRUSTED_PROXIES = 1
    codes = [client.get("/", headers={"X-Forwarded-For": f"9.9.9.{i}, 1.2.3.4"}).status_code
             for i in range(6)]
    assert codes == [200] * 5 + [429]  # same real client, new fake IP each time


def test_different_real_clients_have_separate_limits():
    config.TRUSTED_PROXIES = 1
    for _ in range(6):
        client.get("/", headers={"X-Forwarded-For": "1.1.1.1"})
    assert client.get("/", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200


class BrokenRedis:
    async def eval(self, *args):
        raise RedisConnectionError("down")

    def pipeline(self):
        raise RedisConnectionError("down")


def test_redis_down_fails_open_by_default():
    limiter.db = BrokenRedis()
    assert client.get("/").status_code == 200


def test_redis_down_can_fail_closed():
    limiter.db = BrokenRedis()
    config.FAIL_MODE = "closed"
    response = client.get("/")
    assert response.status_code == 503
    assert "Retry-After" in response.headers


def test_browser_gets_page_without_using_a_token():
    for _ in range(10):
        page = client.get("/", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
    assert client.get("/").headers["X-RateLimit-Remaining"] == "4"


def test_stats_count_allowed_and_blocked():
    for _ in range(7):
        client.get("/")
    data = client.get("/stats").json()
    assert data["available"] is True
    assert len(data["allowed"]) == len(data["blocked"]) == 60
    assert sum(data["allowed"]) == 5
    assert sum(data["blocked"]) == 2


def test_stats_survives_redis_down_and_is_not_limited():
    limiter.db = BrokenRedis()
    for _ in range(10):
        data = client.get("/stats").json()
        assert data["available"] is False
        assert sum(data["allowed"]) == 0


def test_search_route_has_a_stricter_limit():
    codes = [client.get("/search?q=x").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    blocked = client.get("/search")
    assert blocked.headers["X-RateLimit-Limit"] == "2"


def test_routes_do_not_share_buckets():
    for _ in range(3):
        client.get("/search")
    home = client.get("/")
    assert home.status_code == 200
    assert home.headers["X-RateLimit-Remaining"] == "4"


def test_api_key_plan_gets_bigger_search_limit():
    config.API_KEYS["test"] = "free"
    codes = [client.get("/search", headers={"X-API-Key": "test"}).status_code
             for _ in range(11)]
    assert codes == [200] * 10 + [429]