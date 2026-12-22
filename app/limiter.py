"""Token bucket: each request takes a token, tokens refill over time.
Every decision is also counted per second so the demo page can chart it."""
import time

import redis.asyncio as redis

from app import config

WINDOW = 60  # seconds shown on the chart

db = redis.from_url(config.REDIS_URL, socket_timeout=1) if config.REDIS_URL else None
buckets = {}  # in-memory storage: key -> (tokens, last_time)
counts = {}   # in-memory stats: second -> [allowed, blocked]

# Redis runs this as one step, so two requests can't take the same token.
# KEYS[2] is a hash holding one minute of counters: a<second> / b<second>.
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
redis.call('HINCRBY', KEYS[2], (allowed == 1 and 'a' or 'b') .. ARGV[3], 1)
redis.call('EXPIRE', KEYS[2], 180)
return {allowed, tostring(tokens)}
"""


async def take_token(key, capacity, rate):
    """Return (allowed, tokens_left)."""
    if db:
        now = int(time.time())
        allowed, tokens = await db.eval(
            LUA, 2, key, f"stats:{now // 60}", capacity, rate, now % 60)
        return bool(allowed), float(tokens)

    now = time.monotonic()
    tokens, last = buckets.get(key, (capacity, now))
    tokens = min(capacity, tokens + (now - last) * rate)
    allowed = tokens >= 1
    if allowed:
        tokens -= 1
    buckets[key] = (tokens, now)
    if len(buckets) > 10_000:  # forget clients whose bucket is full again
        for k, (t, seen) in list(buckets.items()):
            if t + (now - seen) * rate >= capacity:
                del buckets[k]

    second = int(time.time())
    counts.setdefault(second, [0, 0])[0 if allowed else 1] += 1
    if len(counts) > 300:
        for s in [s for s in counts if s < second - 120]:
            del counts[s]
    return allowed, tokens


async def series():
    """Per-second (allowed, blocked) counts for the last WINDOW seconds."""
    now = int(time.time())
    seconds = range(now - WINDOW + 1, now + 1)
    allowed, blocked = [], []
    if db:
        minutes = sorted({s // 60 for s in seconds})
        pipe = db.pipeline()
        for m in minutes:
            pipe.hgetall(f"stats:{m}")
        raw = dict(zip(minutes, await pipe.execute()))
        for s in seconds:
            h = raw[s // 60]
            allowed.append(int(h.get(f"a{s % 60}".encode(), 0)))
            blocked.append(int(h.get(f"b{s % 60}".encode(), 0)))
    else:
        for s in seconds:
            a, b = counts.get(s, (0, 0))
            allowed.append(a)
            blocked.append(b)
    return allowed, blocked