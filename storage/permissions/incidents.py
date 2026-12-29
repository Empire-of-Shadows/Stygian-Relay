# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""PermissionIncidents - runtime permission failures, one open record per server and feature.

When an elevated Discord call is skipped for a missing permission, or Discord refuses it
(``Forbidden``), the bot records an incident; when the call next works, the incident is
cleared. The admin panel and the dashboard read the open ones and show them as a Missing
permissions notice on the feature (owner ruling 2026-12-20). No discord import: the
collection is injected, as ``usage/counter.py`` takes its collection.

Document (one per server and feature):

    _id         "<guild_id>:<feature>"
    guild_id    str            the server's id (ecosystem convention: ids as strings)
    feature     str            the manifest feature key
    missing     [str]          the permission names, sorted (empty when no permission
                               fixes it, such as a role above the bot)
    where       str            a short note of the call site (at most 200 characters)
    text        str            what the admin reads: the refusal text the guard found (at
                               most 1000 characters). A role above the bot or a dangerous
                               role names no permission but is fixable by an admin, and a
                               runtime role need not be a manifest setting, so the panel
                               shows this text instead of re-deriving it
    server_scope bool          (2026-12-21) True only when the failure was fixable by a
                               server-wide grant alone: every name it records was missing
                               SERVER-WIDE (``discord_facts.incident_server_scope``). The
                               panel's re-check may close an incident by "the bot now holds
                               those permissions server-wide" only when it is True; any
                               other incident (a channel overwrite, a role above the bot, a
                               refusal nothing explained) closes when the call next works.
                               A record without the field reads as False
    target      str            (2026-12-21, only on a record of a ``per_target`` feature)
                               the target the failure is about (TheCodex: the role id a
                               role button hands out). Its ``_id`` is then
                               "<guild_id>:<feature>:<target>", so each target of one
                               feature has its own record, closed on its own. A record
                               without it is the feature's one record, as before. No
                               index changes: ``_id`` is unique per record either way,
                               and ``guild_id_1`` still serves every read. For a
                               feature with ``target_kind="custom"`` (2026-12-29) it is
                               the bot's own id (a rule's UUID), not a role or channel
    failed_in   str            (2026-12-29, only on a record kept for ANOTHER server's
                               failure: the guard's ``record_guild=``) the id of the
                               server whose permissions refused the call, when that is not
                               ``guild_id``. ``guild_id`` is the server that owns the work
                               (a forwarding rule's), and the only one that is shown it.
                               A reader looking at ``guild_id``'s permissions can neither
                               judge nor fix it, so it is never closed by a re-check and
                               offers no grant link, and its ``server_scope`` is always
                               False. It closes when the call next works, when its target
                               is gone, or on an explicit clear. No member data
    removal_of  str            (2026-12-21, only on a record a refused role REMOVAL
                               opened) the id of the role being taken away. A later
                               successful removal of that role closes the record; a
                               record anything else opened has no such field (each such
                               write unsets it), so a removal never closes it
    first_seen  int            Unix seconds, set on insert
    last_seen   int            Unix seconds, on every write
    count       int            how many failures were seen (approximate: occurrences
                               throttled in memory are added on the next write and lost
                               on a restart)

The engine ``CollectionManager.update_one`` also stamps ``updated_at``.

No TTL: an incident lives until the call works again or the feature is switched off (the
caller clears it then). A departed server's incidents go with ``forget_guild``,
and those other servers hold about it (``failed_in``) with ``forget_failures_in``.

Registry entry for a bot that wires it (``storage/settings/collections.py``)::

    "permission_incidents": CollectionConfig(
        name="PermissionIncidents", database=<the bot's settings database>,
        indexes=[IndexModel([("guild_id", ASCENDING)], name="guild_id_1")],
    ),

Cost. A failing hot path writes the same key with the same ``missing`` and ``text`` at most
once per ``throttle_seconds`` (60). A working hot path costs nothing: ``clear`` deletes only a key
this process believes open, or has not seen yet (once per key per process start, which is
what clears an incident left by an earlier run). Only this process's own records and
clears are tracked; a record written by another process is found by that first clear.

Never raises to the caller: a storage error is logged (type only) and swallowed, and the
in-memory state is left so the next call tries again. A cancellation is not swallowed.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..log import get_logger

logger = get_logger("PermissionIncidents")

DEFAULT_THROTTLE_SECONDS = 60.0
MAX_WHERE_LENGTH = 200
MAX_TEXT_LENGTH = 1000

_OPEN = "open"
_CLOSED = "closed"


def incident_id(guild_id: Any, feature: str, target: Any = None) -> str:
    """The document id of a server's incident for one feature, or (2026-12-21) for one
    target of a ``per_target`` feature."""
    if target is None:
        return f"{guild_id}:{feature}"
    return f"{guild_id}:{feature}:{target}"


def _target_part(target: Any) -> Optional[str]:
    """A target as the text stored on the record, or None for no target (None, or
    nothing but spaces)."""
    if target is None:
        return None
    text = str(getattr(target, "id", target)).strip()
    return text or None


class PermissionIncidents:
    """Record, clear and list runtime permission failures.

    Args:
        collection: the engine ``CollectionManager`` of the bot's ``PermissionIncidents``
            collection (anything with the same ``update_one`` / ``delete_one`` /
            ``delete_many`` / ``find_many`` coroutines).
        throttle_seconds: how long the same key with the same ``missing`` is not written
            again.
        clock: returns the current Unix time in seconds.
    """

    def __init__(self, collection: Any, *, throttle_seconds: float = DEFAULT_THROTTLE_SECONDS,
                 clock: Optional[Callable[[], float]] = None):
        self._collection = collection
        self.throttle_seconds = throttle_seconds
        self._clock = clock or time.time
        # key -> ((missing, text, server_scope, removal_of, failed_in), written at) of this
        # process's last successful record write.
        self._written: Dict[str, Tuple[tuple, float]] = {}
        # key -> failures seen since that write and not yet counted in the document.
        self._unwritten: Dict[str, int] = {}
        # key -> _OPEN or _CLOSED, as far as this process knows. Absent: not seen yet.
        self._state: Dict[str, str] = {}
        # key -> the role id a refused removal opened this process's last record with,
        # or None when something else opened it (2026-12-21). Absent: not written here.
        self._removal: Dict[str, Optional[str]] = {}
        # key -> the removal role ids already asked about since the key was last written.
        self._removal_checked: Dict[str, set] = {}

    @staticmethod
    def _key_parts(guild_id: Any, feature: Any) -> Optional[Tuple[str, str]]:
        if guild_id is None or feature is None:
            return None
        gid = str(guild_id).strip()
        name = str(feature).strip()
        if not gid or not name:
            return None
        return gid, name

    async def record(self, guild_id: Any, feature: str, missing: Iterable[str] = (),
                     where: str = "", text: str = "", server_scope: bool = False,
                     target: Any = None, removal_of: Any = None,
                     failed_in: Any = None) -> bool:
        """Record a failure of ``feature`` in one server. ``text`` is what the admin reads
        (the refusal text); ``server_scope`` whether a server-wide grant alone fixes it
        (the module docstring); ``target`` (2026-12-21) the target of a ``per_target``
        feature, which gets its own record (None: the feature's one record, as before).
        ``removal_of`` (2026-12-21, B2): the id of the role a refused REMOVAL was taking
        away, stored as ``removal_of`` so a later successful removal of that role closes
        it (``clear(..., removal_of=)``); any other record unsets the field, so a record
        an ADD opened is never closed by a removal.
        ``failed_in`` (2026-12-29): the server whose permissions refused the call, for a
        record kept under another server (the module docstring). Given and different from
        ``guild_id`` it is stored and ``server_scope`` is stored False; given and the same
        it unsets a mark an earlier failure left; None (the default) writes what was always
        written, so a caller that uses it for a feature passes it on every record of it.
        Returns True when it was written (False: throttled, bad input, or the write
        failed and was logged)."""
        parts = self._key_parts(guild_id, feature)
        if parts is None:
            return False
        gid, name = parts
        aim = _target_part(target)
        key = incident_id(gid, name, aim)
        try:
            names = tuple(sorted({str(n) for n in (missing or ())}))
        except Exception:
            names = ()
        body = str(text or "")[:MAX_TEXT_LENGTH]
        origin = _target_part(failed_in)
        elsewhere = origin if origin != gid else None
        # What another server lacks says nothing about this one (2026-12-29).
        scope = server_scope is True and elsewhere is None
        removed = _target_part(removal_of)
        identity = (names, body, scope, removed, elsewhere)
        now = self._clock()
        last = self._written.get(key)
        if (last is not None and last[0] == identity and self._state.get(key) == _OPEN
                and now - last[1] < self.throttle_seconds):
            self._unwritten[key] = self._unwritten.get(key, 0) + 1
            return False
        stamp = int(now)
        update = {
            "$set": {
                "guild_id": gid,
                "feature": name,
                "missing": list(names),
                "where": str(where or "")[:MAX_WHERE_LENGTH],
                "text": body,
                "server_scope": scope,
                "last_seen": stamp,
            },
            "$setOnInsert": {"first_seen": stamp},
            "$inc": {"count": 1 + self._unwritten.get(key, 0)},
        }
        if aim is not None:
            update["$set"]["target"] = aim
        if removed is not None:
            update["$set"]["removal_of"] = removed
        else:
            # Opened by anything but a removal: a removal's success must not close it.
            update["$unset"] = {"removal_of": ""}
        if elsewhere is not None:
            update["$set"]["failed_in"] = elsewhere
        elif origin is not None:
            update.setdefault("$unset", {})["failed_in"] = ""
        try:
            await self._collection.update_one({"_id": key}, update, upsert=True)
        except Exception as exc:
            logger.warning(f"Permission incident not recorded ({type(exc).__name__}) "
                           f"guild={gid} feature={name}")
            self._unwritten[key] = self._unwritten.get(key, 0) + 1
            return False
        self._written[key] = (identity, now)
        self._unwritten.pop(key, None)
        self._state[key] = _OPEN
        self._removal[key] = removed
        self._removal_checked.pop(key, None)
        return True

    async def clear(self, guild_id: Any, feature: str, target: Any = None,
                    removal_of: Any = None) -> bool:
        """The feature works again (or was switched off): drop its open incident. Returns
        True when a delete was issued. Issues none for a key this process knows is closed,
        so a working hot path costs no write. ``target`` (2026-12-21) drops only that
        target's record of a ``per_target`` feature; None drops the feature's one record,
        as before (every target at once is ``clear_every_target``).

        ``removal_of`` (2026-12-21, B2): a REMOVAL of that role worked. Only a record a
        refused removal of the same role opened is dropped (``delete_one`` on the id AND
        ``removal_of``); a record an add opened stays. No write when this process knows
        the key is closed, knows its record was opened by something else, or already
        asked once for this role since the key was last written."""
        parts = self._key_parts(guild_id, feature)
        if parts is None:
            return False
        key = incident_id(*parts, _target_part(target))
        if self._state.get(key) == _CLOSED:
            return False
        removed = _target_part(removal_of)
        if removed is not None:
            return await self._clear_removal(key, parts, removed)
        try:
            await self._collection.delete_one({"_id": key})
        except Exception as exc:
            logger.warning(f"Permission incident not cleared ({type(exc).__name__}) "
                           f"guild={parts[0]} feature={parts[1]}")
            return False
        self._state[key] = _CLOSED
        self._written.pop(key, None)
        self._unwritten.pop(key, None)
        self._removal.pop(key, None)
        self._removal_checked.pop(key, None)
        return True

    async def _clear_removal(self, key: str, parts: Tuple[str, str], removed: str) -> bool:
        """``clear(..., removal_of=)``: drop the record only when a refused removal of
        ``removed`` opened it."""
        if key in self._removal and self._removal[key] != removed:
            return False
        if key not in self._removal and removed in self._removal_checked.get(key, ()):
            return False
        try:
            deleted = await self._collection.delete_one({"_id": key, "removal_of": removed})
        except Exception as exc:
            logger.warning(f"Permission incident not cleared ({type(exc).__name__}) "
                           f"guild={parts[0]} feature={parts[1]}")
            return False
        count = getattr(deleted, "deleted_count", deleted)
        if count is True or (isinstance(count, int) and not isinstance(count, bool) and count > 0):
            self._state[key] = _CLOSED
            self._written.pop(key, None)
            self._unwritten.pop(key, None)
            self._removal.pop(key, None)
            self._removal_checked.pop(key, None)
            return True
        # Nothing of that removal was open (an add's record, or none): ask no more for
        # this role until the key is written again.
        self._removal_checked.setdefault(key, set()).add(removed)
        if self._removal.get(key) == removed:
            self._removal.pop(key, None)
        return True

    async def clear_every_target(self, guild_id: Any, feature: str) -> bool:
        """Drop EVERY record of ``feature`` in one server (2026-12-21): its one record
        and each target's record of a ``per_target`` feature, for a feature switched off
        or a setting change that closes all of them. One ``delete_many`` on the server and
        feature (a record written by another process is found too). Returns True when the
        delete was issued (False: bad input, or the delete failed and was logged)."""
        parts = self._key_parts(guild_id, feature)
        if parts is None:
            return False
        gid, name = parts
        key = incident_id(gid, name)
        try:
            await self._collection.delete_many({"guild_id": gid, "feature": name})
        except Exception as exc:
            logger.warning(f"Permission incidents not cleared ({type(exc).__name__}) "
                           f"guild={gid} feature={name}")
            return False
        prefix = key + ":"
        for table in (self._written, self._unwritten, self._removal, self._removal_checked):
            for known in [k for k in table if k == key or k.startswith(prefix)]:
                del table[known]
        for known in [k for k in self._state if k.startswith(prefix)]:
            self._state[known] = _CLOSED
        self._state[key] = _CLOSED
        return True

    async def clear_targets_except(self, guild_id: Any, feature: str, keep: Any) -> bool:
        """Drop every TARGET record of ``feature`` in one server whose target is not in
        ``keep`` (2026-12-21, B12): a dashboard save of a guide or board closes the
        incidents of the role buttons it no longer has, as the panel's page does when
        drawn (``PERMISSION_TARGETS``). One ``delete_many`` (records with no target are
        never touched). Returns True when the delete was issued (False: bad input, or the
        delete failed and was logged)."""
        parts = self._key_parts(guild_id, feature)
        if parts is None:
            return False
        gid, name = parts
        kept = sorted({str(t).strip() for t in (keep or ()) if str(t).strip()})
        try:
            await self._collection.delete_many(
                {"guild_id": gid, "feature": name, "target": {"$exists": True, "$nin": kept}})
        except Exception as exc:
            logger.warning(f"Permission incidents not cleared ({type(exc).__name__}) "
                           f"guild={gid} feature={name}")
            return False
        prefix = incident_id(gid, name) + ":"
        gone = [k for k in self._state if k.startswith(prefix) and k[len(prefix):] not in kept]
        for table in (self._written, self._unwritten, self._removal, self._removal_checked):
            for known in [k for k in table if k.startswith(prefix) and k[len(prefix):] not in kept]:
                del table[known]
        for known in gone:
            self._state[known] = _CLOSED
        return True

    async def open_for(self, guild_id: Any) -> List[Dict[str, Any]]:
        """Every open incident of one server (empty on a read error, which is logged)."""
        if guild_id is None:
            return []
        gid = str(guild_id).strip()
        if not gid:
            return []
        try:
            return list(await self._collection.find_many({"guild_id": gid}) or [])
        except Exception as exc:
            logger.warning(f"Permission incidents not read ({type(exc).__name__}) guild={gid}")
            return []

    async def forget_guild(self, guild_id: Any) -> int:
        """Delete every incident of a server the bot left, and what this process remembers
        about them. Returns how many documents were deleted (0 on an error, logged)."""
        if guild_id is None:
            return 0
        gid = str(guild_id).strip()
        if not gid:
            return 0
        prefix = f"{gid}:"
        for table in (self._written, self._unwritten, self._state, self._removal,
                      self._removal_checked):
            for key in [k for k in table if k.startswith(prefix)]:
                del table[key]
        try:
            return int(await self._collection.delete_many({"guild_id": gid}) or 0)
        except Exception as exc:
            logger.warning(f"Permission incidents not deleted ({type(exc).__name__}) guild={gid}")
            return 0

    async def forget_failures_in(self, guild_id: Any) -> int:
        """Delete every record OTHER servers hold about a failure in this one (``failed_in``,
        2026-12-29), for a server the bot left: they name it and its channel. What this
        process remembers of them goes too, so the next failure is written at once. Returns
        how many documents were deleted (0 on an error, logged)."""
        gid = _target_part(guild_id)
        if gid is None:
            return 0
        for key in [k for k, (identity, _at) in self._written.items() if identity[-1] == gid]:
            for table in (self._written, self._unwritten, self._state, self._removal,
                          self._removal_checked):
                table.pop(key, None)
        try:
            return int(await self._collection.delete_many({"failed_in": gid}) or 0)
        except Exception as exc:
            logger.warning(f"Permission incidents not deleted ({type(exc).__name__}) failed_in={gid}")
            return 0


# The bot's collection registry, beside this package (``storage.settings.collections`` in a
# bot), named here so the engine's own tests can point it at a stand-in.
_REGISTRY_MODULE = f"{__name__.rsplit('.', 2)[0]}.settings.collections"


class ProcessIncidents:
    """The ONE ``PermissionIncidents`` of a process, built on first use (2026-12-22, round
    D3; until then each opted-in bot's ``storage/settings/incidents.py`` carried its own
    copy of this accessor).

    The store remembers which incidents this process already closed, so a working feature
    costs no write; that only holds while every writer and reader in the process shares one
    instance. A bot opts in by declaring, in ``storage/settings/incidents.py``::

        INCIDENTS_COLLECTION_KEY = "permission_incidents"
        get_incidents = ProcessIncidents(INCIDENTS_COLLECTION_KEY)

    The runtime guard (``guard.py``) and the admin binding ``PERMISSION_INCIDENTS`` both
    call that ``get_incidents()``.

    ``key`` is the registry key of the incident collection, read from the bot's registry
    (``storage.settings.collections`` ``db_manager.get_collection_manager(key)``) on the
    first call, because the collection exists only after ``db_manager.initialize()``.
    ``collection`` (a zero-argument callable returning the collection) replaces that
    lookup. A call that cannot build the store raises and caches nothing, so the next call
    tries again. ``store`` is the instance once built (None before)."""

    def __init__(self, key: str, *, collection: Optional[Callable[[], Any]] = None) -> None:
        self.key = key
        self._collection = collection
        self.store: Optional[PermissionIncidents] = None

    def _collection_manager(self) -> Any:
        if self._collection is not None:
            return self._collection()
        import importlib

        registry = importlib.import_module(_REGISTRY_MODULE)  # lazy: the registry pulls the engine
        return registry.db_manager.get_collection_manager(self.key)

    def __call__(self) -> PermissionIncidents:
        """The process-wide incident store, created on the first call that can build it."""
        if self.store is None:
            self.store = PermissionIncidents(self._collection_manager())
        return self.store
