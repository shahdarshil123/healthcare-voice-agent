"""Rate limiting: at most N requests per time window from one IP address, for endpoints attackers like.

Account lockout (app/auth.py) protects ONE account from many password guesses. Rate limiting protects against one
computer trying MANY accounts (or flooding sign-ups). Both are needed.

The counts are kept in the server's memory: simple, but they reset on restart and aren't shared between several
server processes. Phase 7 (Redis) moves them to a shared store.
"""

import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from app.errors import TooManyRequests


class RateLimiter:
    """A "sliding window": remembers when each recent request happened, and refuses once there are too many."""

    def __init__(self, name: str, max_requests: int, window_seconds: int):
        self.name = name
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()  # FastAPI runs normal (def) endpoints in several threads at once

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window_seconds:  # forget requests older than the window
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = int(hits[0] + self.window_seconds - now) + 1
                raise TooManyRequests("Too many attempts. Please wait a moment and try again.",
                                      headers={"Retry-After": str(retry_after)})
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def __call__(self, request: Request) -> None:
        """Use as a FastAPI dependency: dependencies=[Depends(login_limiter)]."""
        self.check(request.client.host if request.client else "unknown")


login_limiter = RateLimiter("login", max_requests=10, window_seconds=60)
register_limiter = RateLimiter("register", max_requests=5, window_seconds=600)

ALL_LIMITERS = [login_limiter, register_limiter]
