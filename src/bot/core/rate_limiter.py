"""Memory-bounded sliding-window rate limiter for anti-flood and brute-force defense."""

from __future__ import annotations

import math
import time
from collections import deque

from bot.core.exceptions import RateLimitExceededError


class SlidingWindowRateLimiter:
    """Tracks per-user, per-bucket request timestamps with automatic stale key eviction."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int,
        max_tracked_keys: int = 50_000,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds < 1:
            raise ValueError("window_seconds must be >= 1")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self._buckets: dict[tuple[str, int], deque[float]] = {}
        self._last_prune: float | None = None

    def _prune_stale(self, now: float) -> None:
        cutoff = now - self.window_seconds
        stale_keys = [
            key
            for key, timestamps in self._buckets.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for key in stale_keys:
            del self._buckets[key]
        # Hard cap fallback against memory exhaustion from distributed unique IDs
        if len(self._buckets) >= self.max_tracked_keys:
            excess = len(self._buckets) - self.max_tracked_keys + 1
            for key in list(self._buckets.keys())[:excess]:
                del self._buckets[key]
        self._last_prune = now

    def check_and_record(
        self,
        user_id: int,
        *,
        bucket: str = "global",
        now: float | None = None,
    ) -> None:
        """Raise RateLimitExceededError if quota exceeded; otherwise record current request."""
        current = time.monotonic() if now is None else now
        if self._last_prune is None:
            self._last_prune = current
        elif (
            current - self._last_prune >= self.window_seconds
            or len(self._buckets) >= self.max_tracked_keys
        ):
            self._prune_stale(current)

        key = (bucket, user_id)
        dq = self._buckets.get(key)
        if dq is None:
            dq = deque()
            self._buckets[key] = dq

        cutoff = current - self.window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()

        if len(dq) >= self.max_requests:
            retry_after = max(1, math.ceil(self.window_seconds - (current - dq[0])))
            raise RateLimitExceededError(retry_after_seconds=retry_after)

        dq.append(current)

    def reset_user(self, user_id: int) -> None:
        """Clear rate-limit history for a specific user."""
        for key in [k for k in self._buckets if k[1] == user_id]:
            del self._buckets[key]
