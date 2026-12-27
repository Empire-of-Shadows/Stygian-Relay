# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""UserPreferenceCache - cached per-user preference / opt-out lookup.

Capability: cached user-preference flags. Promoted from TheHost's ``user_privacy`` module: a
short-TTL, per-user cache of boolean flags (privacy / leaderboard opt-out) so hot write paths
(leaderboard increments, drops) don't hit Mongo on every event.

Genericized: the bot injects the collection key, the document field that holds the flag map
(``"leaderboard"`` for TheHost), the known flag keys, and an optional ``global`` key whose
truth gates everything. ``guild_id``/``user_id`` follow the engine's ``str`` convention is not
forced here (preferences are user-scoped); the id is used as given and cached by ``str(id)``.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional, Sequence

from ..helpers.lru_cache import TimedLRUCache
from ..core.collection_manager import CollectionManager
from ..error_text import describe_error
from ..logging_compat import get_logger

logger = get_logger("UserPreferenceCache")


class _UnknownFlags(dict):
    """The flag map of a user whose preferences could not be read (``unknown_opts_out``).

    A type of its own rather than a reserved key, so no stored flag can be taken for it.
    """


class UserPreferenceCache:
    """Cache of per-user boolean preference flags.

    Args:
        manager: the ``CollectionManager`` for the preferences collection.
        id_field: the document field identifying the user (default ``"user_id"``).
        flags_field: the document sub-dict holding the boolean flags (default ``"leaderboard"``).
        keys: the known flag keys (e.g. per-game opt-out keys). Pass ``None`` for
            DYNAMIC keys: every key saved in the document's flag map is copied
            (EcomRebuild pattern - opt-out flags keyed by guild id).
        global_key: a flag INSIDE ``flags_field`` whose truth means "opted out of
            everything" (default ``"global"``); pass ``None`` to disable.
        global_field: a TOP-LEVEL document field whose truth means "opted out of
            everything" (e.g. EcomRebuild's ``opted_out_all``, a sibling of the
            per-guild ``opted_out_guilds`` map, not a key inside it). ``None`` to
            disable. Either/both of global_key and global_field may be set.
        max_size / ttl: bound and freshness (seconds) of the per-user cache.
        unknown_opts_out: what a FAILED read answers. ``False`` (default): "not opted out",
            cached for the TTL like any answer. ``True``: opted out of every key, and not
            cached for that user. A member with no document is not a failed read: nothing is
            saved for them, so they are not opted out either way.
        unknown_window: only with ``unknown_opts_out``. Seconds after a failed read during
            which every user without a cached answer is answered "opted out" at once, with
            no read, so a database that is down costs its timeouts only to the calls already
            reading when it fails, not to every click. When the window has passed ONE call reads again (the others keep the quick
            answer while it does); a read that succeeds closes the window for everyone. A
            user's own cached answer is still served inside the window: it was read from the
            database less than ``ttl`` ago, so it is better than "unknown". ``0``: no window,
            every call reads.
    """

    # Reserved cache-map key holding the top-level global flag's value.
    _GLOBAL_FIELD_SLOT = "__global_field__"
    # Reserved cache-map key holding per-guild flag maps ({str(guild_id): {key: bool}}).
    _GUILDS_SLOT = "__guilds__"

    def __init__(
        self,
        manager: CollectionManager,
        *,
        id_field: str = "user_id",
        flags_field: str = "leaderboard",
        keys: Optional[Sequence[str]] = (),
        global_key: Optional[str] = "global",
        global_field: Optional[str] = None,
        guilds_field: Optional[str] = "guilds",
        max_size: int = 5000,
        ttl: int = 60,
        unknown_opts_out: bool = False,
        unknown_window: float = 15.0,
    ):
        self._mgr = manager
        self._id_field = id_field
        self._flags_field = flags_field
        # keys=None => dynamic mode: copy every saved key (per-guild flag maps).
        self._keys = tuple(keys) if keys is not None else None
        self._global_key = global_key
        self._global_field = global_field
        self._guilds_field = guilds_field
        self._unknown_opts_out = unknown_opts_out
        self._unknown_window = unknown_window
        # Until when (monotonic) an unread user is answered "unknown" without a read.
        self._unknown_until: Optional[float] = None
        self._cache = TimedLRUCache(max_size=max_size, timeout=ttl)

    def _empty(self) -> dict:
        flags = {k: False for k in self._keys} if self._keys is not None else {}
        if self._global_key:
            flags[self._global_key] = False
        if self._global_field:
            flags[self._GLOBAL_FIELD_SLOT] = False
        if self._guilds_field:
            flags[self._GUILDS_SLOT] = {}
        return flags

    def _unknown(self) -> dict:
        """Every known switch on, for a reader of ``get_flags``; the checks go by the type."""
        flags = _UnknownFlags(self._empty())
        for slot in flags:
            if slot != self._GUILDS_SLOT:
                flags[slot] = True
        return flags

    def _inside_unknown_window(self) -> bool:
        """Whether to answer "unknown" without reading. The first call after the window has
        passed is told no, and moves the window on so the calls beside it do not all wait."""
        if self._unknown_until is None:
            return False
        now = time.monotonic()
        if now < self._unknown_until:
            return True
        self._unknown_until = now + self._unknown_window
        return False

    async def _load(self, user_id: Any) -> dict:
        flags = self._empty()
        try:
            doc = await self._mgr.find_one({self._id_field: user_id})
        except Exception as e:
            # No id, no exception text and no traceback: the user may have asked not to be
            # recorded, and a driver error can repeat the query. The collection manager logs
            # the error itself.
            logger.error(f"Failed to load a user's preferences ({describe_error(e)})")
            if not self._unknown_opts_out:
                return flags
            self._unknown_until = time.monotonic() + self._unknown_window
            return self._unknown()
        self._unknown_until = None
        if not doc:
            return flags
        if self._global_field:
            flags[self._GLOBAL_FIELD_SLOT] = bool(doc.get(self._global_field))
        saved = doc.get(self._flags_field) or {}
        if isinstance(saved, Mapping):
            if self._keys is None:
                # Dynamic mode: mirror the whole saved map (bool-coerced).
                for key, val in saved.items():
                    flags[str(key)] = bool(val)
            else:
                for key in flags:
                    if key in saved:
                        flags[key] = bool(saved[key])
        if self._guilds_field:
            raw_guilds = doc.get(self._guilds_field) or {}
            if isinstance(raw_guilds, Mapping):
                parsed_guilds: dict[str, dict[str, bool]] = {}
                for gid, gmap in raw_guilds.items():
                    if not isinstance(gmap, Mapping):
                        continue
                    g_flags: dict[str, bool] = {}
                    if self._keys is None:
                        for key, val in gmap.items():
                            g_flags[str(key)] = bool(val)
                    else:
                        for key in self._keys:
                            if key in gmap:
                                g_flags[key] = bool(gmap[key])
                        if self._global_key and self._global_key in gmap:
                            g_flags[self._global_key] = bool(gmap[self._global_key])
                    parsed_guilds[str(gid)] = g_flags
                flags[self._GUILDS_SLOT] = parsed_guilds
        return flags

    async def get_flags(self, user_id: Any) -> dict:
        """Capability: cached preference flags. Returns the user's flag map, served from cache
        when fresh (defaults to all-``False`` when no document or on error; on error all
        ``True`` with ``unknown_opts_out``, for everyone unread, for ``unknown_window``)."""
        ck = str(user_id)
        cached = self._cache.get(ck)
        if cached is not None:
            return cached
        if self._inside_unknown_window():
            return self._unknown()
        flags = await self._load(user_id)
        if isinstance(flags, _UnknownFlags):
            return flags
        self._cache.set(ck, flags)
        return flags

    async def is_opted_out(self, user_id: Any, key: str, guild_id: Any = None) -> bool:
        """Capability: opt-out check. ``True`` if the user set ``key`` or either global flag,
        account-wide or (when ``guild_id`` is given) for that specific server. Also ``True``
        when the read failed and the cache was built with ``unknown_opts_out``."""
        flags = await self.get_flags(user_id)
        if isinstance(flags, _UnknownFlags):
            return True
        if self._global_key and flags.get(self._global_key):
            return True
        if self._global_field and flags.get(self._GLOBAL_FIELD_SLOT):
            return True
        if bool(flags.get(key, False)):
            return True
        if guild_id is not None and self._guilds_field:
            gflags = (flags.get(self._GUILDS_SLOT) or {}).get(str(guild_id))
            if gflags:
                if self._global_key and gflags.get(self._global_key):
                    return True
                if bool(gflags.get(key, False)):
                    return True
        return False

    async def is_globally_opted_out(self, user_id: Any, guild_id: Any = None) -> bool:
        """``True`` if the user set either global opt-out (account-wide, or for ``guild_id``),
        or when the read failed and the cache was built with ``unknown_opts_out``."""
        flags = await self.get_flags(user_id)
        if isinstance(flags, _UnknownFlags):
            return True
        if self._global_key and flags.get(self._global_key):
            return True
        if self._global_field and flags.get(self._GLOBAL_FIELD_SLOT):
            return True
        if guild_id is not None and self._guilds_field:
            gflags = (flags.get(self._GUILDS_SLOT) or {}).get(str(guild_id))
            if gflags and self._global_key and gflags.get(self._global_key):
                return True
        return False

    def invalidate(self, user_id: Any) -> None:
        """Drop one user's cached flags (call after a preference mutation)."""
        self._cache.delete(str(user_id))

    def invalidate_all(self) -> None:
        """Drop every cached user's flags."""
        self._cache.clear()
