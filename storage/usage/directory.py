# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""GuildDirectory - the bot's own list of the servers it is in, for its dashboard.

One document per server the bot has ever been in:

    guild_id      str              the server's id, unique
    name          str              capped at ``MAX_NAME_LENGTH``
    icon          str or None      the icon hash (not a URL)
    member_count  int or None
    present       bool             False once the bot has left
    first_seen_at datetime         UTC
    updated_at    datetime         UTC
    left_at       datetime or None UTC, set while ``present`` is False

Nothing about a member is stored, only the server's own public name, icon and size.

Duck-typed over discord.py's ``Guild`` (``id``, ``name``, ``icon``, ``member_count``,
``approximate_member_count``, ``unavailable``) so this module never imports discord.py.
The methods raise what the collection raises; the caller decides how to log it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Mapping, Optional

from ..logging_compat import get_logger

logger = get_logger("GuildDirectory")

MAX_NAME_LENGTH = 100


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _icon_hash(guild: Any) -> Optional[str]:
    icon = getattr(guild, "icon", None)
    if icon is None:
        return None
    if isinstance(icon, str):
        return icon or None
    key = getattr(icon, "key", None)  # discord.Asset keeps the hash as ``key``
    return key if isinstance(key, str) and key else None


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def guild_member_count(guild: Any) -> Optional[int]:
    """Discord's approximate count when the object carries one (``fetch_guilds(with_counts=
    True)``), otherwise the gateway's ``member_count``; None when neither is a count."""
    approx = _count(getattr(guild, "approximate_member_count", None))
    if approx is not None:
        return approx
    return _count(getattr(guild, "member_count", None))


class GuildDirectory:
    """Writes the bot's server list into its ``guild_directory`` collection.

    Args:
        collection: the engine ``CollectionManager`` of that collection (anything with the
            same ``update_one`` / ``update_many`` coroutines).
        clock: returns the current UTC time.
    """

    def __init__(self, collection: Any, *, clock: Optional[Callable[[], datetime]] = None):
        self._collection = collection
        self._clock = clock or _utc_now

    def now(self) -> datetime:
        """The current UTC time by this directory's clock. A refresh pass takes it before it
        gathers its server list and hands it to ``mark_missing_as_left(written_before=)``."""
        return self._clock()

    async def upsert(self, guild: Any, *, with_member_count: bool = True) -> bool:
        """Record that the bot is in ``guild`` now: name, icon and (optionally) size.

        ``with_member_count=False`` leaves a stored count alone, for events whose guild
        object carries a count older than the stored one. A name or icon the object does not
        carry (an unavailable server) is not overwritten either.
        """
        now = self._clock()
        gid = str(guild.id)
        fields: Dict[str, Any] = {"present": True, "left_at": None, "updated_at": now}
        on_insert: Dict[str, Any] = {"first_seen_at": now}

        name = getattr(guild, "name", None)
        if isinstance(name, str) and name.strip():
            fields["name"] = name[:MAX_NAME_LENGTH]
        else:
            on_insert["name"] = ""
        if not getattr(guild, "unavailable", False):
            fields["icon"] = _icon_hash(guild)
        else:
            on_insert["icon"] = None

        count = guild_member_count(guild) if with_member_count else None
        if count is not None:
            fields["member_count"] = count
        else:
            on_insert["member_count"] = None

        return bool(await self._collection.update_one(
            {"guild_id": gid}, {"$set": fields, "$setOnInsert": on_insert}, upsert=True))

    async def mark_left(self, guild_id: Any) -> bool:
        """The bot is no longer in this server. A server never recorded stays unrecorded."""
        now = self._clock()
        return bool(await self._collection.update_one(
            {"guild_id": str(guild_id)},
            {"$set": {"present": False, "left_at": now, "updated_at": now}},
        ))

    async def sync(self, guilds: Iterable[Any], *, ready: bool = True) -> Dict[str, Any]:
        """Bring the directory in line with the servers the bot is in right now.

        Upserts every server in ``guilds`` and marks every stored present server that is not
        in it, and was not written since this pass began, as left. Does NOTHING when the bot
        is not ready or the list is empty: an empty or half-filled cache must never mark
        every server as left. One server failing to
        upsert is logged (type only) and the rest carry on; it is still treated as present.
        """
        guild_list = [g for g in (guilds or []) if g is not None]
        if not ready or not guild_list:
            logger.warning(
                f"Guild directory sync skipped (ready={ready}, guilds={len(guild_list)}); "
                f"nothing is marked as left"
            )
            return {"skipped": True, "upserted": 0, "failed": 0, "marked_left": 0}

        # The list was taken before this pass began; a server joined while the upserts
        # below await is not in it, so rows written from here on are never marked left.
        started = self._clock()
        upserted = failed = 0
        for guild in guild_list:
            try:
                await self.upsert(guild)
                upserted += 1
            except Exception as exc:
                failed += 1
                logger.warning(
                    f"Guild directory upsert failed for guild_id={getattr(guild, 'id', None)} "
                    f"({type(exc).__name__})"
                )

        marked_left = await self.mark_missing_as_left(
            [g.id for g in guild_list], written_before=started)
        return {
            "skipped": False,
            "upserted": upserted,
            "failed": failed,
            "marked_left": marked_left,
        }

    async def mark_missing_as_left(
        self,
        present_guild_ids: Iterable[Any],
        *,
        written_before: Optional[datetime] = None,
    ) -> int:
        """Mark every stored present server whose id is NOT in ``present_guild_ids`` as left.

        Pass only a COMPLETE list of the servers the bot is in (a finished ``sync`` list, or a
        ``fetch_guilds`` that ran to the end without an error). An empty list marks nothing,
        so a failed or empty answer can never empty the directory. Returns how many were
        marked.

        ``written_before`` (optional, a UTC ``datetime``): only a row NOT written at or after
        that moment may be marked. Pass the time a refresh pass began, taken before its
        server list was gathered, so a server joined while the pass awaited (its upsert
        stamps ``updated_at``, which the engine ``CollectionManager`` sets to the write
        time) is never marked as left by a list that could not contain it. A row whose
        ``updated_at`` is missing or not a date is not protected. Not given, every missing
        present row is marked, exactly as before. The moment is cut down to the whole
        millisecond, because MongoDB stores dates in milliseconds: a write in the same
        millisecond as the start, but after it, is stored as that same millisecond and so
        is still protected.
        """
        present_ids = [str(gid) for gid in (present_guild_ids or []) if gid is not None]
        if not present_ids:
            logger.warning("Mark-missing skipped: empty server list; nothing is marked as left")
            return 0
        now = self._clock()
        flt: Dict[str, Any] = {"present": True, "guild_id": {"$nin": present_ids}}
        if written_before is not None:
            cutoff = written_before.replace(
                microsecond=written_before.microsecond // 1000 * 1000)
            flt["updated_at"] = {"$not": {"$gte": cutoff}}
        marked_left = await self._collection.update_many(
            flt,
            {"$set": {"present": False, "left_at": now, "updated_at": now}},
        )
        return int(marked_left or 0)

    async def set_member_counts(self, counts: Mapping[Any, Any]) -> int:
        """Store fresh member counts, ``{guild_id: count}``. Only servers already in the
        directory are updated; a value that is not a count is skipped. One server failing is
        logged (type only) and the rest carry on. Returns how many writes went through
        without an error (an unchanged count still counts)."""
        written = 0
        for guild_id, value in (counts or {}).items():
            count = _count(value)
            if count is None or guild_id is None:
                continue
            now = self._clock()
            try:
                await self._collection.update_one(
                    {"guild_id": str(guild_id)},
                    {"$set": {"member_count": count, "updated_at": now}},
                )
                written += 1
            except Exception as exc:
                logger.warning(
                    f"Member count update failed for guild_id={guild_id} ({type(exc).__name__})")
        return written
