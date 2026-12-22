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
}