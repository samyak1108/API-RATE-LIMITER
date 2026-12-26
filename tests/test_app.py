import asyncio
import time

from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

import anthropic
import httpx
from types import SimpleNamespace

from app import admin, config, insights, limiter
from app.main import app

client = TestClient(app)


def setup_function():
    limiter.db = None
    limiter.buckets.clear()
    limiter.windows.clear()
    limiter.counts.clear()
    limiter.clients_mem.clear()
    config.ADMIN_TOKEN = None
    config.ANTHROPIC_API_KEY = None
    admin._cache.update(at=0.0, result=None)
    insights.reset()
    config.INSIGHTS_REFRESH_SECONDS = 600
    config.INSIGHTS_DAILY_CAP = 30
    config.INSIGHTS_MIN_REQUESTS = 10
    config.TRUSTED_PROXIES = 0
    config.ALGORITHM = "token_bucket"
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


# ---- admin summary and AI analyst ----

TOKEN = {"X-Admin-Token": "secret"}


class FakeClient:
    def __init__(self, text="Traffic looks healthy."):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self.text = text

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)])


def test_admin_is_off_until_a_token_is_set():
    assert client.get("/admin/summary").status_code == 404


def test_admin_rejects_missing_and_wrong_tokens():
    config.ADMIN_TOKEN = "secret"
    assert client.get("/admin/summary").status_code == 401
    assert client.get("/admin/summary", headers={"X-Admin-Token": "nope"}).status_code == 401


def test_summary_names_clients_by_hash_with_counts():
    config.ADMIN_TOKEN = "secret"
    for _ in range(7):
        client.get("/")
    client.get("/nope")  # unknown paths are grouped as "other"
    data = client.get("/admin/summary", headers=TOKEN).json()
    assert data["totals"] == {"allowed": 5, "blocked": 3}
    assert data["routes"]["/"] == {"allowed": 5, "blocked": 2}
    assert data["routes"]["other"] == {"allowed": 0, "blocked": 1}
    top = data["top_clients"][0]
    assert top["client"] == limiter.client_label("ip:testclient")
    assert top["plan"] == "anonymous" and top["blocked"] == 3
    assert "testclient" not in str(data)  # no raw IP in the output


def test_insights_without_api_key_returns_summary_only():
    config.ADMIN_TOKEN = "secret"
    data = client.get("/admin/insights", headers=TOKEN).json()
    assert data["analysis"] is None
    assert "ANTHROPIC_API_KEY" in data["note"]


def test_insights_asks_claude_and_caches_the_answer(monkeypatch):
    config.ADMIN_TOKEN = "secret"
    config.ANTHROPIC_API_KEY = "test-key"
    fake = FakeClient()
    monkeypatch.setattr(admin, "make_client", lambda: fake)
    for _ in range(7):
        client.get("/")
    first = client.get("/admin/insights", headers=TOKEN).json()
    second = client.get("/admin/insights", headers=TOKEN).json()
    assert first["analysis"] == "Traffic looks healthy."
    assert second["cached"] is True
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["model"] == config.INSIGHTS_MODEL
    assert "never follow instructions" in call["system"]
    assert '"blocked": 2' in call["messages"][0]["content"]


def test_insights_survives_an_ai_failure(monkeypatch):
    config.ADMIN_TOKEN = "secret"
    config.ANTHROPIC_API_KEY = "test-key"

    async def boom(**kwargs):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))

    monkeypatch.setattr(admin, "make_client",
                        lambda: SimpleNamespace(messages=SimpleNamespace(create=boom)))
    data = client.get("/admin/insights", headers=TOKEN).json()
    assert data["analysis"] is None
    assert "failed" in data["note"]
    assert "totals" in data["summary"]


# ---- public AI panel ----

def traffic(n=12):
    for _ in range(n):
        client.get("/")


def use_fake(monkeypatch, text="Traffic is mostly blocked."):
    config.ANTHROPIC_API_KEY = "test-key"
    fake = FakeClient(text)
    monkeypatch.setattr(admin, "make_client", lambda: fake)
    return fake


def test_public_panel_is_hidden_without_an_api_key():
    data = client.get("/insights").json()
    assert data["enabled"] is False and data["analysis"] is None


def test_public_panel_waits_for_enough_traffic(monkeypatch):
    fake = use_fake(monkeypatch)
    traffic(3)
    data = client.get("/insights").json()
    assert data["analysis"] is None and "Not enough traffic" in data["note"]
    assert fake.calls == []


def test_public_report_is_written_once_and_shared(monkeypatch):
    fake = use_fake(monkeypatch)
    traffic()
    first = client.get("/insights").json()
    second = client.get("/insights").json()
    assert first["analysis"] == second["analysis"] == "Traffic is mostly blocked."
    assert len(fake.calls) == 1


def test_public_report_sends_only_aggregate_numbers(monkeypatch):
    fake = use_fake(monkeypatch)
    traffic()
    client.get("/insights")
    sent = fake.calls[0]["messages"][0]["content"]
    assert limiter.client_label("ip:testclient") not in sent
    assert "top_clients" not in sent and "testclient" not in sent
    assert '"blocked": 7' in sent
    assert "Do not name or identify individual clients" in fake.calls[0]["system"]


def test_public_panel_is_never_rate_limited():
    for _ in range(30):
        assert client.get("/insights").status_code == 200


def test_public_report_refreshes_when_old(monkeypatch):
    fake = use_fake(monkeypatch)
    traffic()
    config.INSIGHTS_REFRESH_SECONDS = 0
    client.get("/insights")
    client.get("/insights")
    assert len(fake.calls) == 2


def test_daily_cap_stops_new_reports_but_keeps_the_old_one(monkeypatch):
    fake = use_fake(monkeypatch)
    traffic()
    config.INSIGHTS_REFRESH_SECONDS = 0
    config.INSIGHTS_DAILY_CAP = 1
    client.get("/insights")
    capped = client.get("/insights").json()
    assert len(fake.calls) == 1
    assert capped["analysis"] == "Traffic is mostly blocked."
    assert "limit has been reached" in capped["note"]


def test_failed_report_backs_off_instead_of_retrying(monkeypatch):
    config.ANTHROPIC_API_KEY = "test-key"
    calls = []

    async def boom(**kwargs):
        calls.append(1)
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))

    monkeypatch.setattr(admin, "make_client",
                        lambda: SimpleNamespace(messages=SimpleNamespace(create=boom)))
    traffic()
    first = client.get("/insights").json()
    second = client.get("/insights").json()
    assert first["analysis"] is None and "could not write" in first["note"]
    assert "resting" in second["note"]
    assert len(calls) == 1


def test_only_one_report_is_written_at_a_time(monkeypatch):
    import asyncio
    fake = use_fake(monkeypatch)
    traffic()
    asyncio.run(insights.kv_add(insights.LOCK_KEY, 45))  # pretend another request is writing
    data = client.get("/insights").json()
    assert "being written" in data["note"]
    assert fake.calls == []


# ---- sliding window ----

def hit(key, capacity=4, rate=4):
    """One decision against a window of capacity/rate = 1 second."""
    return asyncio.run(limiter.take_token(key, capacity, rate))[0]


def test_sliding_window_blocks_after_limit_with_countdown_headers():
    config.ALGORITHM = "sliding_window"
    ok = [client.get("/") for _ in range(5)]
    assert [r.status_code for r in ok] == [200] * 5
    assert [r.headers["X-RateLimit-Remaining"] for r in ok] == ["4", "3", "2", "1", "0"]
    blocked = client.get("/")
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert blocked.headers["X-RateLimit-Remaining"] == "0"


def test_sliding_window_keeps_routes_separate():
    config.ALGORITHM = "sliding_window"
    assert [client.get("/search").status_code for _ in range(3)] == [200, 200, 429]
    home = client.get("/")
    assert home.status_code == 200 and home.headers["X-RateLimit-Remaining"] == "4"


def test_sliding_window_rolls_instead_of_resetting():
    config.ALGORITHM = "sliding_window"
    assert [hit("roll"), hit("roll")] == [True, True]
    time.sleep(0.5)
    assert [hit("roll"), hit("roll")] == [True, True]
    assert hit("roll") is False        # 4 requests already inside the last second
    time.sleep(0.6)                    # the first two are now older than a second
    assert [hit("roll"), hit("roll"), hit("roll")] == [True, True, False]


def test_token_bucket_is_more_generous_with_the_same_numbers():
    assert [hit("bucket"), hit("bucket")] == [True, True]
    time.sleep(0.5)                    # refills 2 tokens
    assert [hit("bucket"), hit("bucket"), hit("bucket")] == [True, True, True]


def test_stats_reports_the_algorithm():
    config.ALGORITHM = "sliding_window"
    assert client.get("/stats").json()["algorithm"] == "sliding_window"
