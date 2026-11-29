"""Small in-process TTL cache with single-flight for expensive read paths.

The public catalog endpoints rebuild the same payload for every request, which
pegs the API workers when a few clients load the web player at once. This cache
collapses those rebuilds inside a worker and makes concurrent callers wait for
one build instead of starting their own.

It is deliberately in-process: the values are short-lived (tens of seconds) and
cheap to lose on restart, so Redis serialisation is not worth the round trip.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any


class TTLCache:
    """A per-key TTL cache whose misses are de-duplicated (single flight)."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def get(self, key: str) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= time.monotonic():
            self._entries.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            return
        self._entries[key] = (time.monotonic() + ttl_seconds, value)

    async def get_or_create(
        self,
        key: str,
        ttl_seconds: float,
        factory: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Return the cached value, or build it once and cache it.

        A factory that raises is not cached, so the next caller retries.
        """
        cached = self.get(key)
        if cached is not None:
            return cached
        async with self._lock_for(key):
            # Another caller may have filled the cache while we waited.
            cached = self.get(key)
            if cached is not None:
                return cached
            value = await factory()
            self.set(key, value, ttl_seconds)
            return value

    def clear(self) -> None:
        self._entries.clear()
