# API Rate Limiter

Token bucket rate limiter built with FastAPI and Redis.

## Folders
    app/config.py       settings: plans, keys, Redis address
    app/limiter.py      the token bucket (memory or Redis)
    app/main.py         web app and routes
    tests/test_app.py   tests (memory mode)
    docker-compose.yml  local Redis

## How a request flows
main.py finds who is calling, limiter.py takes a token, then the request is allowed or gets a 429.

## Run locally
1. `pip install -r requirements.txt`
2. Copy `.env.example` to a new file named `.env`
3. Start Redis (needs Docker Desktop running): `docker compose up -d`
4. `python -m uvicorn app.main:app --reload --env-file .env`
5. Open http://127.0.0.1:8000

No Docker? Delete the REDIS_URL line from `.env` to use memory.

## Test
    python -m pytest

## Deploy on Render
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'`
- Environment variables: `API_KEYS` (long random keys) and `REDIS_URL` (from your hosted Redis)
- Live Link - https://api-rate-limiter-b6r6.onrender.com

## Limitations
- A client can fake its IP address with the start command above
- If Redis is down, rate limits fall back to per-process memory and are no longer shared across workers
