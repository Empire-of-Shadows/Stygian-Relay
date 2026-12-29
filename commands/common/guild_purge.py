"""Deletes the data of servers the bot is no longer in but never saw leave.

Relay deletes a server's data the moment the bot is removed (``startup/bot.py``
``on_guild_remove``). Two cases never reach that handler (owner decisions 2026-12-09):

- a server that removed the bot while it was OFFLINE: no removal event ever arrives;
- data left over from servers that removed the bot earlier (their usage counts and server
  directory record from before 2026-12-08, or anything a failed delete left behind).

Both are found the same way, by this cog, after startup and then every hour: every server
id that owns stored data (the settings document, the server directory including servers
already marked left, the usage counts, the open permission failures) is compared with the servers the bot is in. A server
the bot is not in, with no purge record yet, gets one due ``RECONCILED_PURGE_GRACE_SECONDS``
(48 hours) from the moment it was found. NEVER an immediate delete, whatever the live rule
is, so one bad startup cannot delete anything.

The same sweep runs the records that fell due (and the retries a failed live delete left).
Before deleting it asks again: the guild cache first, then Discord itself, where only
"unknown guild" or "no access" counts as gone; any other answer keeps the data and the
record for the next sweep. The bot back in the server cancels the record. The delete is
``startup.bot.purge_guild_data``, the one delete path, which removes the record last.

Fails safe: nothing runs in a process that is not the production application
(``storage/settings/production_app.py``: a development bot on the same database is in none
of the production servers), nothing runs before the gateway is ready and ``on_ready``'s
startup phases are done (``bot._init_done``), an unavailable server (a Discord outage) is a server the bot is
in, a bot that reports no servers judges nothing gone, an id that names no server never
reaches a filter, and one failing server never stops the rest. Every read is a distinct over
an index on a server id or a read of the small purge collection, so a sweep never scans
member data; at most ``RECONCILE_MAX_NEW_PER_RUN`` new records and ``PURGE_MAX_PER_RUN``
purges per sweep, the rest wait for the next one.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, Optional

import discord
from discord.ext import commands

import startup.bot as startup_bot
from storage.log import get_logger
from storage.settings.collections import db_manager
from storage.settings.production_app import owns_stored_data
from storage.settings.pending_purges import (
    REASON_NOT_IN_SERVER,
    PendingPurgeStore,
    valid_guild_id,
)

logger = get_logger("GuildPurge")

#: How long a server found holding data while the bot is not in it keeps its data.
RECONCILED_PURGE_GRACE_SECONDS = 48 * 60 * 60
#: How often stored data is compared and due purges are run.
SWEEP_INTERVAL_SECONDS = 60 * 60
#: How often the sweep checks whether the startup phases have finished.
STARTUP_POLL_SECONDS = 5
#: At most this many new purge records per sweep.
RECONCILE_MAX_NEW_PER_RUN = 100
#: At most this many purges per sweep.
PURGE_MAX_PER_RUN = 50
#: The registry keys and fields whose guild ids say a server still has stored data (all
#: indexed). The permission failures name two servers: the rule's and the one that refused.
RECONCILE_SOURCES = (
    ("guild_settings", "guild_id"),
    ("guild_directory", "guild_id"),
    ("usage_daily", "guild_id"),
    ("permission_incidents", "guild_id"),
    ("permission_incidents", "failed_in"),
)

MEMBER_IN = "in"
MEMBER_GONE = "gone"
MEMBER_UNKNOWN = "unknown"


class GuildPurge(commands.Cog):
    def __init__(self, bot: commands.Bot, store: Optional[PendingPurgeStore] = None,
                 clock: Callable[[], float] = time.time):
        self.bot = bot
        self.store = store or PendingPurgeStore()
        self._clock = clock
        self._loop_task: Optional[asyncio.Task] = None

    async def cog_load(self) -> None:
        self._loop_task = asyncio.create_task(self._run_forever(), name="guild_purge_loop")

    async def cog_unload(self) -> None:
        task, self._loop_task = self._loop_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def fully_started(self) -> bool:
        """The gateway is ready AND on_ready's startup phases have all run."""
        try:
            ready = bool(self.bot.is_ready())
        except Exception:
            return False
        return ready and bool(getattr(self.bot, "_init_done", False))

    async def _run_forever(self) -> None:
        await self.bot.wait_until_ready()
        while not self.fully_started():
            await asyncio.sleep(STARTUP_POLL_SECONDS)
        while True:
            try:
                await self.sweep_once()
            except Exception as exc:
                logger.error(f"Data purge sweep failed ({type(exc).__name__})")
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)

    async def sweep_once(self) -> Dict[str, Any]:
        """One sweep: record the servers found holding data while the bot is not in them,
        then run the purges that are due."""
        if not self.fully_started():
            logger.info("Data purge sweep skipped: the bot has not finished starting")
            return {"skipped": True}
        now = int(self._clock())
        recorded = await self.reconcile(now)
        outcome = await self.run_due(now)
        outcome["recorded"] = recorded
        outcome["skipped"] = False
        if recorded or outcome["purged"] or outcome["cancelled"] or outcome["failed"]:
            logger.info(
                f"Data purge sweep: recorded={recorded} purged={outcome['purged']} "
                f"cancelled={outcome['cancelled']} waiting={outcome['waiting']} "
                f"failed={outcome['failed']}"
            )
        return outcome

    def _present_ids(self) -> set:
        # bot.guilds holds unavailable servers too (marked unavailable, never removed).
        return {str(g.id) for g in list(getattr(self.bot, "guilds", None) or [])}

    async def reconcile(self, now: int) -> int:
        """Give every server the bot is not in, but still holds data for, a purge record due
        48 hours from now. Returns how many were written. Only the production application
        may (a development bot on the same database is in none of these servers)."""
        if not owns_stored_data(self.bot):
            return 0
        present = self._present_ids()
        if not present:
            logger.warning("Data purge check skipped: the bot reports no servers, so none is judged gone")
            return 0
        try:
            on_file = {valid_guild_id(g) for g in await self.store.guild_ids()}
        except Exception as exc:
            logger.error(f"Data purge check skipped: could not read the purge records ({type(exc).__name__})")
            return 0

        stored: set = set()
        skipped_ids = 0
        for key, field in RECONCILE_SOURCES:
            try:
                raw_ids = await db_manager.get_collection_manager(key).collection.distinct(field)
            except Exception as exc:
                logger.error(f"Data purge check could not read {key} ({type(exc).__name__})")
                continue
            for raw in raw_ids:
                gid = valid_guild_id(raw)
                if gid is None:
                    skipped_ids += 1
                    continue
                stored.add(gid)
        if skipped_ids:
            logger.warning(f"Data purge check skipped {skipped_ids} stored id(s) that name no server")

        departed = sorted((g for g in stored if g not in present and g not in on_file), key=int)
        purge_at = now + RECONCILED_PURGE_GRACE_SECONDS
        written = 0
        for gid in departed[:RECONCILE_MAX_NEW_PER_RUN]:
            if self.bot.get_guild(int(gid)) is not None:
                continue  # came back while this ran
            try:
                await self.store.tombstone(gid, purge_at, now=now, reason=REASON_NOT_IN_SERVER)
            except Exception as exc:
                logger.error(f"Could not record the data purge of guild {gid} ({type(exc).__name__})")
                continue
            written += 1
            logger.info(
                f"Guild {gid} holds stored data but the bot is not in it; its data is deleted "
                f"after {purge_at} (Unix time) unless the bot is added back"
            )
        if len(departed) > RECONCILE_MAX_NEW_PER_RUN:
            logger.info(
                f"Data purge check: {len(departed) - RECONCILE_MAX_NEW_PER_RUN} more server(s) "
                f"wait for the next sweep"
            )
        return written

    async def membership(self, guild_id: str) -> str:
        """Whether the bot is in this server: the cache (unavailable servers included), then
        Discord itself. Only "unknown guild" or "no access" counts as gone; anything else
        (an outage, a timeout) is unknown, which never deletes."""
        if self.bot.get_guild(int(guild_id)) is not None:
            return MEMBER_IN
        try:
            await self.bot.fetch_guild(int(guild_id))
        except (discord.NotFound, discord.Forbidden):
            return MEMBER_GONE
        except Exception as exc:
            logger.warning(f"Could not confirm whether the bot is in guild {guild_id} ({type(exc).__name__})")
            return MEMBER_UNKNOWN
        return MEMBER_IN

    async def run_due(self, now: int) -> Dict[str, int]:
        """Run every purge record that is due, after checking the bot is still not in it.
        Only the production application may; any other leaves every record as it is."""
        outcome = {"purged": 0, "cancelled": 0, "waiting": 0, "failed": 0, "dropped": 0}
        if not owns_stored_data(self.bot):
            outcome["refused"] = 1
            return outcome
        try:
            records = await self.store.all()
        except Exception as exc:
            logger.error(f"Data purge sweep could not read the purge records ({type(exc).__name__})")
            return outcome
        purges = 0
        for record in records:
            try:
                await self._run_one(record, now, outcome, purges < PURGE_MAX_PER_RUN)
            except Exception as exc:
                outcome["failed"] += 1
                logger.error(
                    f"Data purge of guild {record.get('guild_id')!r} failed ({type(exc).__name__})")
            purges = outcome["purged"] + outcome["failed"]
        return outcome

    async def _run_one(self, record: dict, now: int, outcome: Dict[str, int], may_purge: bool) -> None:
        gid = valid_guild_id(record.get("guild_id"))
        purge_at = record.get("purge_at")
        if gid is None or isinstance(purge_at, bool) or not isinstance(purge_at, int):
            # Never reaches a filter. The comparison records the server again if it still
            # holds data, with a fresh 48 hours.
            logger.error(f"Dropping a malformed data purge record: {record!r}")
            await self.store.drop_row(record.get("_id"))
            outcome["dropped"] += 1
            return
        if self.bot.get_guild(int(gid)) is not None:
            await self.store.finish(gid, purge_at)
            outcome["cancelled"] += 1
            logger.info(f"Guild {gid} is back; its pending data purge is cancelled")
            return
        if purge_at > now or not may_purge:
            outcome["waiting"] += 1
            return
        where = await self.membership(gid)
        if where == MEMBER_IN:
            await self.store.finish(gid, purge_at)
            outcome["cancelled"] += 1
            logger.info(f"Discord says the bot is in guild {gid}; its pending data purge is cancelled")
            return
        if where == MEMBER_UNKNOWN:
            outcome["waiting"] += 1
            return
        logger.info(f"Purging the data of guild {gid}: the bot is not in it and its window has passed")
        if await startup_bot.purge_guild_data(gid, purge_at=purge_at):
            outcome["purged"] += 1
            logger.info(f"Data purge of guild {gid} complete")
        else:
            outcome["failed"] += 1
            logger.warning(f"Data purge of guild {gid} did not finish; the next sweep tries again")


async def setup(bot: commands.Bot):
    await bot.add_cog(GuildPurge(bot))
