"""In-memory token-bucket rate limit, one bucket per client (API key, or client IP for failed logins).

The API runs as one process, so memory is enough; buckets of idle clients are dropped after a while.
"""

import math
import time
from collections.abc import Callable
from threading import Lock


class RateLimiter:
    """Allows `per_minute` requests per client and minute, with bursts up to `per_minute`."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic, max_clients: int = 10000):
        if per_minute < 1:
            raise ValueError("per_minute must be at least 1")
        self.per_minute = per_minute
        self._rate = per_minute / 60.0
        self._clock = clock
        self._max_clients = max_clients
        self._buckets: dict[str, tuple[float, float]] = {}  # client -> (tokens, last update)
        self._lock = Lock()

    def allow(self, client: str) -> tuple[bool, int]:
        """Take one token; returns (allowed, seconds until the next token when refused)."""
        with self._lock:
            now = self._clock()
            tokens, last = self._buckets.get(client, (float(self.per_minute), now))
            tokens = min(float(self.per_minute), tokens + (now - last) * self._rate)
            if len(self._buckets) >= self._max_clients and client not in self._buckets:
                self._drop_full(now)
            if tokens >= 1:
                self._buckets[client] = (tokens - 1, now)
                return True, 0
            self._buckets[client] = (tokens, now)
            return False, max(1, math.ceil((1 - tokens) / self._rate))

    def _drop_full(self, now: float) -> None:
        """Forget clients whose bucket has refilled (they would start full anyway)."""
        refill = self.per_minute / self._rate
        self._buckets = {c: (t, last) for c, (t, last) in self._buckets.items() if now - last < refill}
