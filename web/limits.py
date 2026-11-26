"""In-memory abuse limits: per-IP sliding-window rate limits and audit concurrency caps.

In memory on purpose (one process, local for now). Behind several workers or servers this needs
a shared store such as Redis."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """hit(key, limit, window_s) -> (allowed, retry_after_s). A refused hit isn't counted."""

    def __init__(self, clock=time.monotonic, max_keys: int = 50_000):
        self.clock = clock
        self.max_keys = max_keys
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: float) -> tuple[bool, int]:
        if limit <= 0:
            return True, 0
        now = self.clock()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False, max(1, int(q[0] + window_s - now + 0.999))
            q.append(now)
            if len(self._hits) > self.max_keys:
                self._prune(now)
            return True, 0

    def _prune(self, now: float, horizon: float = 86_400) -> None:
        for k in [k for k, q in self._hits.items() if not q or q[-1] <= now - horizon]:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class ConcurrencyGate:
    """At most `per_key` active jobs per IP and `total` overall (queued + running)."""

    def __init__(self, total: int, per_key: int):
        self.total, self.per_key = total, per_key
        self._active: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    def acquire(self, key: str) -> str | None:
        """None when acquired, else 'ip_busy' or 'server_busy'."""
        with self._lock:
            if self._active[key] >= self.per_key:
                return "ip_busy"
            if sum(self._active.values()) >= self.total:
                return "server_busy"
            self._active[key] += 1
            return None

    def release(self, key: str) -> None:
        with self._lock:
            self._active[key] = max(0, self._active[key] - 1)
            if not self._active[key]:
                del self._active[key]

    def active(self, key: str | None = None) -> int:
        with self._lock:
            return self._active.get(key, 0) if key is not None else sum(self._active.values())
