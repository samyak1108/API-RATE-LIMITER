"""Token bucket: each request takes a token, tokens refill over time.
Every decision is also counted: per second (for the chart) and per client
per minute (for the admin summary and the AI analyst)."""
import hashlib
import time

import redis.asyncio as redis

from app import config

WINDOW = 60              # seconds shown on the chart
CLIENT_MINUTES = 15      # how long per-client counts are kept
MAX_CLIENT_FIELDS = 2000  # cap per minute, so a flood of fake clients can't fill Redis

db = redis.from_url(config.REDIS_URL, socket_timeout=1) if config.REDIS_URL else None
buckets = {}      # in-memory storage: key -> (tokens, last_time)
counts = {}       # in-memory chart stats: second -> [allowed, blocked]
clients_mem = {}  # in-memory client stats: minute -> {field: count}

# Redis runs this as one step, so two requests can't take the same token.
# KEYS[2]: one minute of per-second counters (a<second> / b<second>)
# KEYS[3]: one minute of per-client counters (a|plan|client|route / b|...)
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
local field = (allowed == 1 and 'a|' or 'b|') .. ARGV[4]
if redis.call('HEXISTS', KEYS[3], field) == 1 or redis.call('HLEN', KEYS[3]) < tonumber(ARGV[5]) then
  redis.call('HINCRBY', KEYS[3], field, 1)
  redis.call('EXPIRE', KEYS[3], ARGV[6])
end
return {allowed, tostring(tokens)}
"""


def client_label(key):
    """Anonymous name for a client: never shows the real IP or API key."""
    return hashlib.sha256(key.encode()).hexdigest()[:8]


async def take_token(key, capacity, rate, client="unknown", plan="anonymous", route="other"):
    """Return (allowed, tokens_left)."""
    suffix = f"{plan}|{client}|{route}"
    if db:
        now = int(time.time())
        allowed, tokens = await db.eval(
            LUA, 3, key, f"stats:{now // 60}", f"clients:{now // 60}",
            capacity, rate, now % 60, suffix, MAX_CLIENT_FIELDS, CLIENT_MINUTES * 60)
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

    minute = second // 60
    bucket = clients_mem.setdefault(minute, {})
    field = ("a|" if allowed else "b|") + suffix
    if field in bucket or len(bucket) < MAX_CLIENT_FIELDS:
        bucket[field] = bucket.get(field, 0) + 1
    for m in [m for m in clients_mem if m < minute - CLIENT_MINUTES]:
        del clients_mem[m]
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


async def client_counts(minutes=10):
    """Return {field: count} for the last `minutes` minutes, where field is
    'a|plan|client|route' (allowed) or 'b|plan|client|route' (blocked)."""
    this_minute = int(time.time()) // 60
    wanted = list(range(this_minute - minutes + 1, this_minute + 1))
    merged = {}
    if db:
        pipe = db.pipeline()
        for m in wanted:
            pipe.hgetall(f"clients:{m}")
        for h in await pipe.execute():
            for field, n in h.items():
                name = field.decode()
                merged[name] = merged.get(name, 0) + int(n)
    else:
        for m in wanted:
            for field, n in clients_mem.get(m, {}).items():
                merged[field] = merged.get(field, 0) + n
    return merged
