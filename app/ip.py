"""Find the real client IP without trusting what the client says about itself."""
from fastapi import Request

from app import config


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    n = config.TRUSTED_PROXIES
    if n <= 0:
        return peer

    chain = [p.strip()
             for header in request.headers.getlist("x-forwarded-for")
             for p in header.split(",") if p.strip()]
    if len(chain) < n:
        return peer  # the request did not come through our proxies
    # Our proxies append to the END of the list. Anything a client wrote
    # sits further left, so count from the right.
    return chain[-n]
