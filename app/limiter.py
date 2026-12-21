"""Token bucket: each request takes a token, tokens refill over time."""
import logging
import time

import redis.asyncio as redis
from redis.exceptions import RedisError

from app import config

db = redis.from_url(config.REDIS_URL, socket_timeout=1) if config.REDIS_URL else None
buckets = {}  # in-memory storage: key -> (tokens, last_time)
log = logging.getLogger("uvicorn.error")

# Redis runs this as one step, so two requests can't take the same token
LUA = """
local capacity, rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local t = redis.call('TIME')
local now = t[1] + t[2] / 1000000
local data = redis.call('HMGET', KEYS[1], 'tokens', 'last')
local tokens = tonumber(data[1]) or capacity
local last = tonumber(data[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - last) * rate)
local allowed = 0
if tokens >= 1 then
  allowed = 1
  tokens = tokens - 1
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'last', now)
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate))
return {allowed, tostring(tokens)}
"""


async def take_token(key, capacity, rate):
    """Return (allowed, tokens_left)."""
    if db:
        try:
            allowed, tokens = await db.eval(LUA, 1, key, capacity, rate)
            return bool(allowed), float(tokens)
        except RedisError:
            log.warning("Redis unavailable; enforcing rate limit in process memory", exc_info=True)

    now = time.monotonic()
    tokens, last = buckets.get(key, (capacity, now))
    tokens = min(capacity, tokens + (now - last) * rate)
    allowed = tokens >= 1
    if allowed:
        tokens -= 1
    buckets[key] = (tokens, now)
    return allowed, tokens
