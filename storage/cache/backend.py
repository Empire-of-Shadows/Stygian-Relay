# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""CacheBackend - the one interface every cache backend implements.

The storage layer reads through a CacheBackend FIRST and only falls through to MongoDB
on a miss; writes call ``invalidate`` so the cache never serves stale data after a known
mutation. Real-time coherency for mutations made by OTHER processes is handled by
``ChangeStreamWatcher`` (see ``coherency.py``).

Two call surfaces, one backend:

* The six abstract methods (``get``, ``set``, ``delete``, ``invalidate``, ``clear``,
  ``get_stats``) are synchronous. The default backend (``LocalCache``) is in-process and
  effectively free, and some public engine APIs that reach the cache are synchronous
  (``GuildConfigStore.invalidate``/``clear``, ``InteractionStateStore.invalidate``), so the
  sync form stays the contract every backend must implement.
* The ``a*`` methods (``aget``, ``aset``, ``adelete``, ``ainvalidate``, ``aclear``,
  ``aget_stats``) are the async surface. Engine code that already runs inside a coroutine
  calls these. By default each one simply calls its sync twin, so ``LocalCache`` needs no
  override and behaves exactly as before (awaiting a coroutine that never suspends does
  not yield to the event loop). A network backend overrides them with real async I/O so
  the engine's hot paths never block the loop; see ``redis_backend.py``.

One backend object per bot. ``DatabaseManagerBase`` uses the backend the bot's
``build_cache()`` returns exactly as given (selected with ``is not None``, so an empty
``LocalCache``, which is falsy because it defines ``__len__``, is never swapped for a
private one), and hands that same object to every ``CollectionManager``, to the
``ChangeStreamWatcher`` and to ``db_manager.cache``. Its ``max_size`` is therefore the
entry budget for ALL of the bot's collections together, and its stats cover all of them.

New caches must go through a ``CacheBackend``, not a private dict, or a future shared
backend cannot see them. (Some older engine services still keep a private in-process
cache: the ``TimedLRUCache`` in ``SetupGate``, ``UserPreferenceCache`` and
``CachedLoader``, and relay's ``GuildSettingsCache`` (``bot_specific/relay/guild/
guild_manager.py``, its ``premium_cache`` and ``limits_cache``). They stay process-local
whatever backend a bot picks.)

Key convention used by the storage layer (see ``collection_namespace``):
``"eos/<database>.<collection>:<cache_key>"``. The database name keeps two bots (or two
databases of one bot) that share a collection name apart in a shared cache, and the
leading ``"eos/"`` anchors the database name so ``invalidate("eos/<db>.<coll>:")`` drops
exactly one collection's entries under substring matching (MongoDB database names cannot
contain ``/`` or ``.``, so one namespace can never be a substring of another).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

# Root of every key the storage engine writes into a CacheBackend.
CACHE_KEY_ROOT = "eos"


def collection_namespace(database: str, collection: str) -> str:
    """Key prefix for one collection's cached entries: ``"eos/<database>.<collection>:"``.

    ``CollectionManager`` builds every cache key from this, and passing it to
    ``invalidate`` drops that collection's entries and nothing else."""
    return f"{CACHE_KEY_ROOT}/{database}.{collection}:"


def database_namespace(database: str) -> str:
    """Key prefix for engine values that belong to a database but not to one collection:
    ``"eos/<database>/"``. Never a substring of any ``collection_namespace`` (that one
    puts ``.`` after the database name, this one ``/``), so collection invalidation
    never drops these entries."""
    return f"{CACHE_KEY_ROOT}/{database}/"


class CacheBackend(ABC):
    """Abstract cache backend. A bot picks its backend in ``storage/settings/bindings.py``
    (``build_cache()``); the engine never hard-codes one beyond the ``LocalCache`` default."""

    @abstractmethod
    def get(self, key: str, default: Any = None) -> Any:
        """Return the cached value for ``key``, or ``default`` if missing/expired."""

    @abstractmethod
    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """Cache ``value`` under ``key``. ``ttl`` (seconds) overrides the backend default;
        ``None`` uses the backend default."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Drop a single ``key``. Returns whether it existed."""

    @abstractmethod
    def invalidate(self, pattern: Optional[str] = None) -> int:
        """Drop entries whose key contains ``pattern`` (substring match). ``None`` drops
        everything. Returns the number of entries removed."""

    @abstractmethod
    def clear(self) -> None:
        """Drop everything and reset statistics."""

    @abstractmethod
    def get_stats(self) -> dict:
        """Return backend statistics (hits, misses, size, hit_rate, …)."""

    # ── async surface (engine coroutines call these) ─────────────────────────
    # Each default delegates to the sync method, so an in-process backend needs no
    # override. A network backend overrides these with non-blocking I/O.

    async def aget(self, key: str, default: Any = None) -> Any:
        """Async ``get``. Default: calls ``get``."""
        return self.get(key, default)

    async def aset(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """Async ``set``. Default: calls ``set``."""
        return self.set(key, value, ttl=ttl)

    async def adelete(self, key: str) -> bool:
        """Async ``delete``. Default: calls ``delete``."""
        return self.delete(key)

    async def ainvalidate(self, pattern: Optional[str] = None) -> int:
        """Async ``invalidate``. Default: calls ``invalidate``."""
        return self.invalidate(pattern)

    async def aclear(self) -> None:
        """Async ``clear``. Default: calls ``clear``."""
        return self.clear()

    async def aget_stats(self) -> dict:
        """Async ``get_stats``. Default: calls ``get_stats``."""
        return self.get_stats()
