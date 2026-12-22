![tests](https://github.com/samyak1108/API-RATE-LIMITER/actions/workflows/ci.yml/badge.svg)
# API Rate Limiter

Token bucket rate limiter built with FastAPI and Redis.

**Live demo:** https://api-rate-limiter-b6r6.onrender.com/demo
- Live chart on the demo page: allowed vs blocked requests per second (/stats)
## Features
- Limits by API key, or by client IP when there is no valid key
- Plans: anonymous (5/min), free (20/min), pro (100/min)
- Counts shared across servers through Redis
- Atomic check-and-take in one Lua script, so simultaneous requests cannot take the same token
- `429` with `Retry-After`; every response carries `X-RateLimit-Limit` and `X-RateLimit-Remaining`
- Spoof-resistant client IP detection behind proxies
- Choose what happens when Redis is down (`FAIL_MODE`)
- Tests, including a concurrency test against a real Redis, run by GitHub Actions

## Example requests
    curl -i https://api-rate-limiter-b6r6.onrender.com/
    curl -i -H "X-API-Key: YOUR_KEY" https://api-rate-limiter-b6r6.onrender.com/

Blocked response:

    HTTP/1.1 429 Too Many Requests
    retry-after: 12
    x-ratelimit-limit: 5
    x-ratelimit-remaining: 0
    {"error":"Too many requests"}

## How it works
Each client has a bucket of tokens. A request takes one token; tokens refill at a steady rate, so short bursts are allowed but the average stays under the limit. With Redis, the refill-and-take step runs as one Lua script, and Redis's own clock is used so servers cannot disagree on time. Idle buckets expire on their own.

    app/config.py    settings
    app/limiter.py   token bucket (memory or Redis)
    app/ip.py        client IP detection
    app/main.py      middleware and routes
    app/demo.html    demo page

## Settings (environment variables)
| Name | Example | Purpose |
|---|---|---|
| `REDIS_URL` | `rediss://default:PASSWORD@host:6379` | If unset, counts stay in memory |
| `API_KEYS` | `abc123:free,xyz789:pro` | Keys and their plans |
| `TRUSTED_PROXIES` | `2` | How many proxies are in front of the app; `0` ignores `X-Forwarded-For` |
| `FAIL_MODE` | `open` or `closed` | Redis down: allow requests, or answer 503 |

## Run locally
1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env`
3. `python -m uvicorn app.main:app --reload --env-file .env`
4. Open http://127.0.0.1:8000/demo

## Test
    python -m pytest
    REDIS_TEST_URL=redis://localhost:6379 python -m pytest   # adds the Redis tests

## Deploy on Render
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --no-proxy-headers`
- Environment variables: `REDIS_URL`, `API_KEYS`, `TRUSTED_PROXIES`

Find the right `TRUSTED_PROXIES` value: open `/whoami` on your live site with `TRUSTED_PROXIES` unset. `x_forwarded_for` lists the addresses added in front of the app; set `TRUSTED_PROXIES` to how many there are, then check that `ip_used_for_limit` is your own public IP. Then call it with `-H "X-Forwarded-For: 9.9.9.9"`: the IP used must not change.

## Limitations
- Free Render services sleep when idle, so the first request can be slow
- Limits are per client IP or key, not per route
