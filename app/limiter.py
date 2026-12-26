"""The rate limiting algorithms.

Both take the same plan numbers (capacity, rate):
  token_bucket    a bucket holds `capacity` tokens and refills `rate` per second.
  sliding_window  at most `capacity` requests in any rolling window of
                  capacity / rate seconds (5 per 60 s for the anonymous plan).

Every decision is also counted: per second (for the chart) and per client per
minute (for the admin summary and the AI analyst)."""
import hashlib
import math
import time
import uuid
from collections import deque

import redis.asyncio as redis

from app import config

WINDOW = 60              # seconds shown on the chart
CLIENT_MINUTES = 15      # how long per-client counts are kept
MAX_CLIENT_FIELDS = 2000  # cap per minute, so a flood of fake clients can't fill Redis

db = redis.from_url(config.REDIS_URL, socket_timeout=1) if config.REDIS_URL else None
buckets = {}      # memory, token bucket: key -> (tokens, last_time)
windows = {}      # memory, sliding window: key -> deque of request times
counts = {}       # memory chart stats: second -> [allowed, blocked]
clients_mem = {}  # memory client stats: minute -> {field: count}

# Each script runs inside Redis as one step, so two requests can never both
# take the last slot.  KEYS[1]: the client's state.  KEYS[2]: one minute of
# per-second counters.  KEYS[3]: one minute of per-client counters.
BUCKET_LUA = """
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
"""

# A sorted set holds one entry per recent request, scored by its time.
WINDOW_LUA = """
local limit, rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local window = limit / rate
local t = redis.call('TIME')
local now = t[1] + t[2] / 1000000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
local allowed, retry = 0, 0
if count < limit then
  allowed = 1
  count = count + 1
  redis.call('ZADD', KEYS[1], now, ARGV[7])
else
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  retry = math.max(1, math.ceil(tonumber(oldest[2]) + window - now))
end
redis.call('EXPIRE', KEYS[1], math.ceil(window))
"""

RECORD_LUA = """
redis.call('HINCRBY', KEYS[2], (allowed == 1 and 'a' or 'b') .. ARGV[3], 1)
redis.call('EXPIRE', KEYS[2], 180)
local field = (allowed == 1 and 'a|' or 'b|') .. ARGV[4]
if redis.call('HEXISTS', KEYS[3], field) == 1 or redis.call('HLEN', KEYS[3]) < tonumber(ARGV[5]) then
  redis.call('HINCRBY', KEYS[3], field, 1)
  redis.call('EXPIRE', KEYS[3], ARGV[6])
end
"""

SCRIPTS = {
    "token_bucket": BUCKET_LUA + RECORD_LUA + "return {allowed, tostring(tokens)}",
    "sliding_window": WINDOW_LUA + RECORD_LUA + "return {allowed, limit - count, retry}",
}


def client_label(key):
    """Anonymous name for a client: never shows the real IP or API key."""
    return hashlib.sha256(key.encode()).hexdigest()[:8]


def _bucket_memory(key, capacity, rate):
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
    return allowed, tokens, 0 if allowed else math.ceil((1 - tokens) / rate)


def _window_memory(key, capacity, rate):
    now = time.monotonic()
    window = capacity / rate
    log = windows.setdefault(key, deque())
    while log and log[0] <= now - window:
        log.popleft()
    if len(log) < capacity:
        log.append(now)
        allowed, retry = True, 0
    else:
        allowed, retry = False, max(1, math.ceil(log[0] + window - now))
    if len(windows) > 10_000:  # forget clients with nothing recent
        for k in [k for k, v in windows.items() if not v or v[-1] <= now - window]:
            del windows[k]
    return allowed, int(capacity) - len(log), retry


def _record_memory(allowed, suffix):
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


async def take_token(key, capacity, rate, client="unknown", plan="anonymous", route="other"):
    """Decide one request. Returns (allowed, remaining, retry_after_seconds)."""
    suffix = f"{plan}|{client}|{route}"
    algo = config.ALGORITHM
    if algo == "sliding_window":
        key = "sw:" + key  # a different Redis type, so the two never clash

    if db:
        now = int(time.time())
        reply = await db.eval(
            SCRIPTS[algo], 3, key, f"stats:{now // 60}", f"clients:{now // 60}",
            capacity, rate, now % 60, suffix, MAX_CLIENT_FIELDS, CLIENT_MINUTES * 60,
            uuid.uuid4().hex)
        if algo == "sliding_window":
            allowed, left, retry = reply
            return bool(allowed), int(left), int(retry)
        allowed, tokens = reply
        tokens = float(tokens)
        return bool(allowed), tokens, 0 if allowed else math.ceil((1 - tokens) / rate)

    decide = _window_memory if algo == "sliding_window" else _bucket_memory
    allowed, remaining, retry = decide(key, capacity, rate)
    _record_memory(allowed, suffix)
    return allowed, remaining, retry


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
