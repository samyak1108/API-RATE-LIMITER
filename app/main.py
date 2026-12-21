"""The web app: checks the limit before every request."""
import math

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import config, limiter

app = FastAPI()


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    if request.url.path == "/health":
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
    allowed, tokens = await limiter.take_token(key, capacity, rate)

    headers = {"X-RateLimit-Limit": str(capacity),
               "X-RateLimit-Remaining": str(int(tokens))}

    # 3. Block or allow
    if not allowed:
        headers["Retry-After"] = str(math.ceil((1 - tokens) / rate))
        return JSONResponse({"error": "Too many requests"}, 429, headers)

    response = await call_next(request)
    response.headers.update(headers)
    return response


@app.get("/")
def home():
    return {"message": "Request allowed"}


@app.get("/health")
def health():
    return {"status": "ok"}
