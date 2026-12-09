"""Servers whose stored data is due to be deleted (bot-owned seam module, NOT vendored).

Relay deletes a server's data the moment the bot is removed (``startup/bot.py``
``on_guild_remove``). Two cases never reach that handler, and both are written here instead
(``discord_forwarding_bot.PendingGuildPurges``, registry key ``pending_guild_purges``):

- a server the bot is not in but still holds data for: removed while the bot was offline,
  so no removal event ever arrived, or left over from an earlier removal. It is found by
  comparing what is stored against the servers the bot is in
  (``commands/common/guild_purge.py``) and is due 48 hours after it was found, never at once;
- a live removal whose immediate delete did not finish, due at once so the sweep retries it.

One document per server: ``{guild_id, purge_at, detected_at, reason}``, ``guild_id`` a
STRING like every id in this database, the times integer Unix seconds. The document is the
promise to delete, so it has no TTL: it is removed when the bot is back in the server, and
by the purge itself as its last step, only once every delete step succeeded.

Every id passes ``valid_guild_id`` first, so a missing, empty, zero or non-numeric id never
reaches a filter.
"""

from __future__ import annotations

from typing import Any, List, Optional

from pymongo.errors import DuplicateKeyError

from storage.settings.collections import db_manager

COLLECTION_KEY = "pending_guild_purges"

#: Why a server was given a purge date.
REASON_NOT_IN_SERVER = "not_in_server"   # found holding data while the bot is not in it
REASON_RETRY = "retry"                   # a live removal whose delete did not finish


def valid_guild_id(raw: Any) -> Optional[str]:
    """The server a stored or given id names, as the stored STRING form, or None.

    Accepts a string of ASCII digits or an int. Refuses None, an empty, padded,
    non-numeric or zero-led string, a bool, zero or a negative number, and anything past
    a 64-bit snowflake.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        if not (raw.isascii() and raw.isdigit()):
            return None
        value = int(raw)
        if str(value) != raw:
            return None
    else:
        return None
    if value <= 0 or value >= 2 ** 64:
        return None
    return str(value)


class PendingPurgeStore:
    """The stored purge dates. Every write is one atomic operation on the raw collection
    (no read cache in between: a stale answer here would delete or keep the wrong thing)."""

    def __init__(self, collection: Any = None):
        # Injected in tests; resolved from the shared manager otherwise.
        self._collection = collection

    @property
    def _col(self):
        if self._collection is not None:
            return self._collection
        return db_manager.get_collection_manager(COLLECTION_KEY).collection

    async def tombstone(self, guild_id: Any, purge_at: int, *, now: int, reason: str) -> None:
        """Record that this server's data is due to be deleted at ``purge_at``.

        A server already on file keeps the EARLIER of the two dates (``$min``), so a later
        detection never pushes a running deadline back, and a retry is never delayed.
        """
        gid = valid_guild_id(guild_id)
        if gid is None:
            raise ValueError("not a server id")
        update = {
            "$min": {"purge_at": int(purge_at)},
            "$setOnInsert": {"detected_at": int(now), "reason": reason},
        }
        for attempt in (1, 2):
            try:
                await self._col.update_one({"guild_id": gid}, update, upsert=True)
                return
            except DuplicateKeyError:
                # Two upserts raced on the unique guild_id index; the second one now matches.
                if attempt == 2:
                    raise

    async def guild_ids(self) -> set:
        """Every server id on file (a distinct over the unique guild_id index)."""
        return set(await self._col.distinct("guild_id"))

    async def all(self) -> List[dict]:
        """Every record on file, the earliest due first. The collection only ever holds
        servers waiting for a purge, so it stays small."""
        cursor = self._col.find({}, sort=[("purge_at", 1)])
        return [doc async for doc in cursor]

    async def get(self, guild_id: Any) -> Optional[dict]:
        """This server's record as stored now, or None (read straight from the collection)."""
        gid = valid_guild_id(guild_id)
        if gid is None:
            return None
        return await self._col.find_one({"guild_id": gid})

    async def clear(self, guild_id: Any) -> bool:
        """Forget a server's purge date (the bot is back in it). True when one was on file."""
        gid = valid_guild_id(guild_id)
        if gid is None:
            return False
        result = await self._col.delete_one({"guild_id": gid})
        return bool(getattr(result, "deleted_count", 0))

    async def finish(self, guild_id: Any, purge_at: Any) -> bool:
        """Remove the record only if it still holds the date that started this purge, so a
        record a rejoin removed and a later removal wrote again is never lost."""
        gid = valid_guild_id(guild_id)
        if gid is None:
            return False
        result = await self._col.delete_one({"guild_id": gid, "purge_at": purge_at})
        return bool(getattr(result, "deleted_count", 0))

    async def drop_row(self, row_id: Any) -> bool:
        """Remove one malformed record by its ``_id`` (a bad id or date). The comparison
        writes a fresh one if that server still holds data."""
        if row_id is None:
            return False
        result = await self._col.delete_one({"_id": row_id})
        return bool(getattr(result, "deleted_count", 0))
