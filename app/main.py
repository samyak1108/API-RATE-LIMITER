"""The web app: checks the limit before every request."""
import logging
import math
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from redis.exceptions import RedisError

from app import config, limiter

app = FastAPI()
log = logging.getLogger("uvicorn.error")


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    if request.url.path in ("/", "/health", "/demo"):
        return await call_next(request)

    # 1. Who is calling?
    api_key = request.headers.get("X-API-Key")
    if api_key in config.API_KEYS:
        plan, key = config.API_KEYS[api_key], f"key:{api_key}"
    else:
        assert request.client is not None
        plan, key = "anonymous", f"ip:{request.client.host}"
    capacity, rate = config.PLANS[plan]

    # 2. Do they have a token left?
    try:
        allowed, tokens = await limiter.take_token(key, capacity, rate)
    except RedisError:
        log.exception("Redis unavailable, allowing request")
        return await call_next(request)

    headers = {"X-RateLimit-Limit": str(capacity),
               "X-RateLimit-Remaining": str(int(tokens))}

    # 3. Block or allow
    if not allowed:
        headers["Retry-After"] = str(math.ceil((1 - tokens) / rate))
        return JSONResponse({"error": "Too many requests"}, 429, headers)

    response = await call_next(request)
    response.headers.update(headers)
    return response


@app.get("/api/request")
def request_allowed():
    return {"message": "Request allowed"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
@app.get("/demo")
def demo():
    return FileResponse(Path(__file__).parent / "demo.html")