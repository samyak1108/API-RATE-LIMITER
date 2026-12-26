"""All settings live here."""
import os

# plan -> (most requests in a burst, tokens added per second)
PLANS = {"anonymous": (5, 5 / 60), "free": (20, 20 / 60), "pro": (100, 100 / 60)}

# Example: "abc123:free,xyz789:pro"
API_KEYS = dict(p.split(":") for p in os.getenv("API_KEYS", "").split(",") if p)

# Empty means: keep counts in memory
REDIS_URL = os.getenv("REDIS_URL")

# How many proxies sit in front of the app (they each add one address to
# X-Forwarded-For). 0 = ignore that header and use the direct connection.
TRUSTED_PROXIES = int(os.getenv("TRUSTED_PROXIES", "0"))

# If Redis is down: "open" = allow requests, "closed" = reject with 503
FAIL_MODE = os.getenv("FAIL_MODE", "open")

# Routes with their own limits. Each listed route also gets its own bucket,
# so using /search never uses up your tokens for other routes.
# Format: path -> plan -> (burst capacity, tokens added per second)
# Routes not listed here share the plan limits in PLANS above.
ROUTE_LIMITS = {
    "/search": {
        "anonymous": (2, 2 / 60),
        "free": (10, 10 / 60),
        "pro": (50, 50 / 60),
    },
    # Admin routes: separate buckets, so guessing the token or running up
    # AI costs is slow even for someone who has not found the token yet.
    "/admin/summary": {"anonymous": (10, 10 / 60)},
    "/admin/insights": {"anonymous": (3, 3 / 60)},
}

# --- Admin and AI analyst (both are off until you set these) ---
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN")              # needed for /admin/*
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")  # needed for the AI report
INSIGHTS_MODEL = os.getenv("INSIGHTS_MODEL", "claude-haiku-5-5")

# --- Public AI panel on the demo page (cost controls) ---
INSIGHTS_REFRESH_SECONDS = int(os.getenv("INSIGHTS_REFRESH_SECONDS", "600"))  # new report at most this often
INSIGHTS_DAILY_CAP = int(os.getenv("INSIGHTS_DAILY_CAP", "30"))               # reports per UTC day
INSIGHTS_MIN_REQUESTS = int(os.getenv("INSIGHTS_MIN_REQUESTS", "10"))         # need this much traffic to bother

# Which algorithm decides who gets through:
#   token_bucket    allows bursts, then a steady refill (default)
#   sliding_window  never allows more than N requests in any rolling window
ALGORITHM = os.getenv("ALGORITHM", "token_bucket")
if ALGORITHM not in ("token_bucket", "sliding_window"):
    raise ValueError("ALGORITHM must be token_bucket or sliding_window")
