"""The web app: checks the limit before every request."""
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from redis.exceptions import RedisError

from app import admin, config, insights, limiter
from app.ip import client_ip

app = FastAPI()
app.include_router(admin.router)
log = logging.getLogger("uvicorn.error")
FREE_PATHS = ("/health", "/demo", "/whoami", "/stats", "/insights")  # never rate limited
PAGE = Path(__file__).parent / "demo.html"


def wants_page(request: Request) -> bool:
    """True when a browser opens the home address (not an API call)."""
    return request.url.path == "/" and "text/html" in request.headers.get("accept", "")


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    if request.url.path in FREE_PATHS or wants_page(request):
        return await call_next(request)

    # 1. Who is calling?
    api_key = request.headers.get("X-API-Key")
    if api_key in config.API_KEYS:
        plan, key = config.API_KEYS[api_key], f"key:{api_key}"
    else:
        plan, key = "anonymous", f"ip:{client_ip(request)}"
    client = limiter.client_label(key)  # anonymous name used in the admin stats

    path = request.url.path
    route_plans = config.ROUTE_LIMITS.get(path)
    if route_plans:  # this route has its own limits and its own bucket
        capacity, rate = route_plans.get(plan, config.PLANS[plan])
        key += f":{path}"
    else:
        capacity, rate = config.PLANS[plan]
    # Only known routes get their own name in the stats, so strangers
    # cannot fill the stats with made-up paths.
    route = path if (route_plans or path == "/") else "other"

    # 2. Do they have a token left?
    try:
        allowed, remaining, retry = await limiter.take_token(
            key, capacity, rate, client=client, plan=plan, route=route)
    except RedisError:
        log.exception("Redis unavailable (FAIL_MODE=%s)", config.FAIL_MODE)
        if config.FAIL_MODE == "closed":
            return JSONResponse({"error": "Rate limiter unavailable"}, 503,
                                {"Retry-After": "5"})
        return await call_next(request)

    headers = {"X-RateLimit-Limit": str(capacity),
               "X-RateLimit-Remaining": str(max(0, int(remaining)))}

    # 3. Block or allow
    if not allowed:
        headers["Retry-After"] = str(retry)
        return JSONResponse({"error": "Too many requests"}, 429, headers)

    response = await call_next(request)
    response.headers.update(headers)
    return response


@app.get("/")
def home(request: Request):
    if wants_page(request):
        return FileResponse(PAGE)
    return {"message": "Request allowed"}


@app.get("/search")
def search(q: str = ""):
    """Example of an expensive route that gets a stricter limit."""
    return {"query": q, "results": []}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/stats")
async def stats():
    """Allowed vs blocked requests per second, last 60 seconds (no client data)."""
    try:
        allowed, blocked = await limiter.series()
        available = True
    except RedisError:
        allowed = blocked = [0] * limiter.WINDOW
        available = False
    return {"window": limiter.WINDOW, "allowed": allowed,
            "blocked": blocked, "available": available,
            "algorithm": config.ALGORITHM}


@app.get("/insights")
async def public_insights():
    """One shared, cached AI report about recent traffic (aggregate numbers only)."""
    return await insights.public_report()


@app.get("/whoami")
def whoami(request: Request):
    """Shows what the app sees, to help you set TRUSTED_PROXIES."""
    return {"ip_used_for_limit": client_ip(request),
            "x_forwarded_for": request.headers.get("x-forwarded-for")}


@app.get("/demo")
def demo():
    return FileResponse(PAGE)
