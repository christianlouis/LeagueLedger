"""Small in-process sliding-window rate limiter.

Good enough for a single app container. If LeagueLedger is ever scaled to
several replicas this should move to a shared store (Redis/DB).
"""
from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

PRUNE_THRESHOLD = 10_000


class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """Record a hit for ``key``; return False once the limit is exceeded."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                return False
            hits.append(now)
            return True

    def hit(self, key: str) -> Tuple[bool, int, int]:
        """Record a hit; return ``(allowed, remaining, retry_after_seconds)``.

        Refused hits are not recorded, so a caller who waits is let in again.
        Keys whose window has run out are dropped now and then, so many
        one-off callers (IPs) don't grow the table forever.
        """
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            if len(self._hits) > PRUNE_THRESHOLD:
                for stale in [k for k, hits in self._hits.items() if not hits or hits[-1] <= cutoff]:
                    del self._hits[stale]
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry = max(1, math.ceil(hits[0] + self.window_seconds - now))
                return False, 0, retry
            hits.append(now)
            return True, self.max_requests - len(hits), 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def client_key(request) -> str:
    """Identify the caller: logged-in user id, else client IP."""
    user_id = None
    try:
        user_id = request.session.get("user_id")
    except AssertionError:  # no SessionMiddleware
        pass
    if user_id:
        return f"user:{user_id}"
    client = request.client.host if request.client else "unknown"
    return f"ip:{client}"
