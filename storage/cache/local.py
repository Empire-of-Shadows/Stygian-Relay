# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""LocalCache - the default in-process CacheBackend (TTL + bounded LRU).

This is the fast path for single-process bots: a plain in-memory store with per-key TTL,
LRU eviction (so it can never grow unbounded - fixing the unbounded dict the old
CollectionManager used), substring pattern invalidation, and hit/miss stats.

For the lower-level reusable primitive see ``storage_engine.helpers.lru_cache``.

Full-cache warning (owner ruling 2026-12-24): when ``set`` has to drop a still-live entry
because the cache is at ``max_size``, the cache counts it (``capacity_evictions`` in
``get_stats``) and logs one warning the first time, then at most one per
``CAPACITY_WARNING_QUIET_SECONDS`` while it keeps happening, each later one carrying how
many entries were dropped since the previous warning. A TTL expiry, ``delete``,
``invalidate`` and ``clear`` never count and never warn, and neither does dropping an
entry whose TTL had already run out (it was dead, nothing live was lost). Always on; the
warning changes nothing about what the cache stores or returns.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Optional, Tuple

from ..logging_compat import get_logger
from .backend import CacheBackend

logger = get_logger("LocalCache")

# Sentinel so a cached ``None`` value is distinguishable from "absent".
_MISSING = object()


class LocalCache(CacheBackend):
    """In-process TTL + LRU cache. Not shared across processes (use Redis for that)."""

    # Fewest seconds between two full-cache warnings (the first one is logged at once).
    CAPACITY_WARNING_QUIET_SECONDS = 3600

    def __init__(self, max_size: int = 5000, default_ttl: int = 300):
        if max_size <= 0:
            raise ValueError("max_size must be positive")
        self.max_size = max_size
        self.default_ttl = default_ttl
        # key -> (value, expiry_epoch | None)
        self._store: "OrderedDict[str, Tuple[Any, Optional[float]]]" = OrderedDict()
        self._hits = 0
        self._misses = 0
        # Live entries dropped because the cache was full (reset by ``clear`` with the
        # other statistics), and the full-cache warning's own bookkeeping, which
        # ``clear`` leaves alone so a clear can never make the warning repeat early.
        self._capacity_evictions = 0
        self._evictions_since_warning = 0
        self._capacity_warned = False
        self._next_capacity_warning_at = 0.0

    # ── reads ────────────────────────────────────────────────────────────────
    def get(self, key: str, default: Any = None) -> Any:
        entry = self._store.get(key, _MISSING)
        if entry is _MISSING:
            self._misses += 1
            return default
        value, expiry = entry
        if expiry is not None and time.time() > expiry:
            # expired
            self._store.pop(key, None)
            self._misses += 1
            return default
        self._hits += 1
        self._store.move_to_end(key)  # mark as recently used
        return value

    # ── writes ───────────────────────────────────────────────────────────────
    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        ttl = self.default_ttl if ttl is None else ttl
        expiry = (time.time() + ttl) if ttl and ttl > 0 else None
        if key in self._store:
            self._store.move_to_end(key)
        elif len(self._store) >= self.max_size:
            # evict least-recently-used
            _evicted_value, evicted_expiry = self._store.popitem(last=False)[1]
            # Only a still-live entry counts as dropped for room: one whose TTL already
            # ran out is a TTL expiry, read lazily (``get`` compares the same way).
            now = time.time()
            if evicted_expiry is None or now <= evicted_expiry:
                self._capacity_evictions += 1
                self._evictions_since_warning += 1
                if now >= self._next_capacity_warning_at:
                    self._warn_cache_full(now)
        self._store[key] = (value, expiry)

    def _warn_cache_full(self, now: float) -> None:
        """Log the full-cache warning and start the next quiet period. Names only the
        configured size, a count and the setting to raise: never a key or a value."""
        dropped = self._evictions_since_warning
        if not self._capacity_warned:
            logger.warning(
                "The shared storage cache is full: it holds its configured maximum of "
                "%d entries, so it has started dropping the least recently used entries "
                "to make room for new ones. The bot keeps working, but dropped entries "
                "have to be read from the database again. To give it more room, raise "
                "max_size in CACHE_DEFAULTS in storage/settings/bindings.py. This "
                "warning repeats at most once every %d minutes while it keeps happening.",
                self.max_size,
                self.CAPACITY_WARNING_QUIET_SECONDS // 60,
            )
        else:
            logger.warning(
                "The shared storage cache is still full at its configured maximum of %d "
                "entries. Entries dropped to make room since the last warning: %d. "
                "To give it more room, raise max_size in CACHE_DEFAULTS in "
                "storage/settings/bindings.py.",
                self.max_size,
                dropped,
            )
        self._capacity_warned = True
        self._evictions_since_warning = 0
        self._next_capacity_warning_at = now + self.CAPACITY_WARNING_QUIET_SECONDS

    def delete(self, key: str) -> bool:
        return self._store.pop(key, _MISSING) is not _MISSING

    def invalidate(self, pattern: Optional[str] = None) -> int:
        if pattern is None:
            count = len(self._store)
            self._store.clear()
            return count
        keys = [k for k in self._store if pattern in k]
        for k in keys:
            self._store.pop(k, None)
        return len(keys)

    def clear(self) -> None:
        self._store.clear()
        self._hits = 0
        self._misses = 0
        self._capacity_evictions = 0

    # ── introspection ──────────────────────────────────────────────────────────
    def __contains__(self, key: str) -> bool:
        return self.get(key, _MISSING) is not _MISSING

    def __len__(self) -> int:
        return len(self._store)

    def get_stats(self) -> dict:
        total = self._hits + self._misses
        hit_rate = (self._hits / total * 100) if total else 0.0
        return {
            "backend": "local",
            "hits": self._hits,
            "misses": self._misses,
            "size": len(self._store),
            "max_size": self.max_size,
            "hit_rate": round(hit_rate, 2),
            "capacity_evictions": self._capacity_evictions,
        }
