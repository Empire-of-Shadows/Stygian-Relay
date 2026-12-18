"""Counts how often each feature is used, per server per day, for the fleet staff dashboard.

Two things are kept, both through the engine's ``storage.usage`` package:

- ``discord_forwarding_bot.UsageDaily``: every completed slash command or context menu, and
  every button, select menu or form submit whose id names one of this bot's features, counted
  per server per UTC day. Never who did it, never the channel, never the message.
- ``discord_forwarding_bot.GuildDirectory``: the servers the bot is in (name, icon, member
  count), so the dashboard can open with the server and member totals without asking Discord.

What counts as a component is decided by ``USAGE_RULES``: an id prefix and how many leading
``:`` segments name the feature. ``relay:help:category:<nonce>`` is counted as
``relay:help:category``, ``eos:editor:select:<node>:<nonce>`` as ``eos:editor:select``; an id
no rule matches (discord.py's random ids, the legacy admin ``save_<n>`` buttons) is not
counted at all.

Member counts are refreshed every hour from ``fetch_guilds(with_counts=True)`` (Discord's
approximate count), falling back to the connect-time ``guild.member_count`` for a server the
fetch did not return.

That hourly fetch is also the authoritative list of the servers the bot is in. An
``AutoShardedBot``'s ``AutoShardedConnectionState.parse_ready`` adds the guilds of a new
session to the cache without clearing it, so a server the bot was removed from while
disconnected (no ``guild_remove`` arrives) can stay in ``bot.guilds`` until a restart. So
when, and only when, the fetch ran to the end without an error and returned at least one
server, every directory server missing from it is marked as left. A server the gateway reports
unavailable (an outage) is kept present as well, whatever the fetch says.

Only the production application writes the server directory (``storage/settings/
production_app.py``, 2026-12-09): a development app invited to a production server, or
pointed at the production database, is in none of production's other servers, so its sync
and its hourly refresh would mark every one of them as left, and its join and leave events
would mark a production server present or left by what happened to the development app. In
any other process every directory write (sync, member counts, join, rename, leave) is
skipped, and the hourly refresh fetches nothing; usage counts are not affected.

The listeners never respond to an interaction and never raise; the error handler keeps
``bot.tree.on_error``.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, FrozenSet, Mapping, NamedTuple, Optional, Tuple

import discord
from discord.ext import commands

from storage.log import get_logger
from storage.settings.production_app import owns_stored_data
from storage.usage import (
    KIND_COMMAND,
    KIND_COMPONENT,
    GuildDirectory,
    UsageCounter,
    command_usage_name,
    component_usage_name,
)

logger = get_logger("UsageTracking")


def record_feature(bot: Any, guild_id: Any, feature: str, metric: str = "use", *, count: int = 1,
                   event: bool = True) -> bool:
    """Record a per-feature, per-server domain event without raising.

    ``event`` is passed to ``UsageCounter.record_feature``: leave it True for a feature with
    no counted interaction of its own; ``record_success`` decides it for an action."""
    counter = getattr(bot, "usage_counter", None)
    if counter is None:
        return False
    try:
        return bool(counter.record_feature(guild_id, feature, metric, count=count, event=event))
    except Exception:
        return False


def counts_as_interaction(interaction: Any) -> bool:
    """Whether this cog counts the interaction itself in ``total``: a slash command or
    context menu (counted when it completes), or a component or form submit whose id
    ``USAGE_RULES`` names. Never raises."""
    try:
        if getattr(interaction, "type", None) == discord.InteractionType.application_command:
            return True
        return interaction_usage(interaction) is not None
    except Exception:
        return False


def record_success(interaction: Any, feature: str, metric: str) -> bool:
    """Count a direct action where it succeeded (owner rulings 2026-12-09): never for a
    refusal, never for a press or command that changed nothing, and an undo under its own
    metric. Not an event when the interaction itself is already counted, so the staff
    headline stays one count per use. Never raises."""
    try:
        return record_feature(
            getattr(interaction, "client", None),
            getattr(interaction, "guild_id", None),
            feature,
            metric,
            event=not counts_as_interaction(interaction),
        )
    except Exception:
        return False


#: Commands and presses counted as a feature when they complete. Views and panels only: a
#: command that DOES something is counted where it succeeded instead (``record_success``,
#: listed in ``SUCCESS_COUNTED_COMMANDS``), so a refusal and a no-op count nothing.
COMMAND_FEATURE_MAP: Dict[str, Tuple[str, str]] = {
    "help": ("help", "view"),
    "privacy": ("privacy", "panel_open"),
    "admin panel": ("admin", "panel_open"),
    "premium status": ("premium", "status"),
}

#: The owner's ``/premium-admin`` commands, counted in ``commands/premium/cog.py`` once they
#: took effect: ``reconciled`` (a reconcile that changed something), ``granted``, ``revoked``
#: (a revoke that removed a grant), ``test_granted`` and ``test_revoked``; and the two owner
#: views once an owner has the answer, ``health_viewed`` and ``grants_listed`` (their owner
#: check is in the command body, so a refused press completes normally and must not count).
#: Until 2026-12-09 every ``/premium-admin`` command, refusals included, was ``premium:admin``.
SUCCESS_COUNTED_COMMANDS = frozenset({
    "premium-admin health",
    "premium-admin list",
    "premium-admin reconcile",
    "premium-admin grant",
    "premium-admin revoke",
    "premium-admin test grant",
    "premium-admin test revoke",
})

COMPONENT_FEATURE_MAP: Dict[str, Tuple[str, str]] = {
    "relay:help:category": ("help", "interact"),
    "relay:help:close": ("help", "interact"),
}


def command_feature_usage(command_name: Optional[str]) -> Optional[Tuple[str, str]]:
    if not command_name or command_name in SUCCESS_COUNTED_COMMANDS:
        return None
    mapped = COMMAND_FEATURE_MAP.get(command_name)
    if mapped is not None:
        return mapped
    if command_name.startswith("premium-admin"):
        return ("premium", "admin")
    return None


def component_feature_usage(component_name: Optional[str]) -> Optional[Tuple[str, str]]:
    if not component_name:
        return None
    mapped = COMPONENT_FEATURE_MAP.get(component_name)
    if mapped is not None:
        return mapped
    if component_name.startswith("eos:relayrule:"):
        return ("relay", "rule_wizard")
    if component_name.startswith("eos:privacy:"):
        return ("privacy", "panel_action")
    if component_name.startswith("eos:"):
        return ("admin", "panel_action")
    return None

#: Component id prefix -> leading ``:`` segments that form the counted name.
#: ``relay:help``: the /help category menu and Close button (``commands/help/help_commands.py``).
#: ``eos``: the admin panel, forwarding rule wizard, and /privacy panel ``eos:<module>:<action>``
#: ids (``admin/views/base.py`` ``cid()``).
USAGE_RULES: Dict[str, int] = {
    "relay:help": 3,
    "eos": 3,
}

#: How often member counts are refreshed from Discord.
MEMBER_COUNT_INTERVAL_SECONDS = 60 * 60

#: Interaction types counted by custom id.
COUNTED_INTERACTION_TYPES = (discord.InteractionType.component, discord.InteractionType.modal_submit)


def interaction_usage(
    interaction: Any, rules: Mapping[str, int] = USAGE_RULES
) -> Optional[Tuple[int, str, str]]:
    """``(guild_id, "component", name)`` for a component or form submit this bot counts,
    or None (not a component, a DM, no id, or an id no rule names)."""
    if getattr(interaction, "type", None) not in COUNTED_INTERACTION_TYPES:
        return None
    guild_id = getattr(interaction, "guild_id", None)
    if guild_id is None:
        return None
    data = getattr(interaction, "data", None)
    custom_id = data.get("custom_id") if isinstance(data, dict) else None
    name = component_usage_name(custom_id, rules)
    if name is None:
        return None
    return guild_id, KIND_COMPONENT, name


class GuildSnapshot(NamedTuple):
    """One hourly answer: member counts, and the complete list of servers the bot is in."""

    #: ``{guild_id: member_count}``: Discord's approximate count, else the connect-time one.
    counts: Dict[int, int]
    #: Every server ``fetch_guilds`` returned, or None when the fetch failed part way or
    #: returned nothing. Only a non-None list may be used to mark servers as left.
    listed_ids: Optional[FrozenSet[int]]


async def fetch_member_counts(bot: Any) -> GuildSnapshot:
    """Member counts for the servers the bot is in, and the fetched server list.

    Discord's approximate count from ``fetch_guilds(with_counts=True)`` where it answers, the
    connect-time ``guild.member_count`` for any server it did not return. A failed fetch is
    logged (type only), every server falls back, and ``listed_ids`` is None: what arrived
    before the error is used for counts but is never treated as the full list.
    """
    counts: Dict[int, int] = {}
    listed: set = set()
    complete = True
    try:
        async for guild in bot.fetch_guilds(limit=None, with_counts=True):
            listed.add(int(guild.id))
            count = getattr(guild, "approximate_member_count", None)
            if isinstance(count, int) and not isinstance(count, bool):
                counts[int(guild.id)] = count
    except Exception as exc:
        complete = False
        logger.warning(
            f"Member count fetch failed ({type(exc).__name__}); using connect-time counts"
        )
    for guild in list(getattr(bot, "guilds", []) or []):
        if int(guild.id) in counts:
            continue
        count = getattr(guild, "member_count", None)
        if isinstance(count, int) and not isinstance(count, bool):
            counts[int(guild.id)] = count
    return GuildSnapshot(counts, frozenset(listed) if complete and listed else None)


class UsageTracking(commands.Cog):
    def __init__(self, bot: commands.Bot, counter: UsageCounter, directory: GuildDirectory):
        self.bot = bot
        self.counter = counter
        self.directory = directory
        self._loop_task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        self.counter.start()
        # Cogs load inside the first on_ready, so the on_ready listener below never sees that
        # one: the first directory sync runs from here once the bot reports ready.
        self._loop_task = asyncio.create_task(self._run_forever(), name="usage_tracking_loop")

    async def cog_unload(self) -> None:
        task, self._loop_task = self._loop_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            flushed = await self.counter.close()
            logger.info(f"Usage counts flushed on unload: server_days={flushed}")
        except Exception as exc:
            logger.warning(f"Final usage flush failed ({type(exc).__name__})")

    async def _run_forever(self) -> None:
        await self.bot.wait_until_ready()
        await self.sync_directory()
        while True:
            await self.refresh_member_counts()
            await asyncio.sleep(MEMBER_COUNT_INTERVAL_SECONDS)

    # -- usage ---------------------------------------------------------------

    def record_command(self, interaction: Any, command: Any) -> bool:
        try:
            guild_id = getattr(interaction, "guild_id", None)
            name = command_usage_name(command)
            recorded = self.counter.record(guild_id, KIND_COMMAND, name)
            mapped = command_feature_usage(name)
            if mapped is not None:
                self.counter.record_feature(guild_id, mapped[0], mapped[1], event=False)
            return recorded
        except Exception:
            return False

    def record_interaction(self, interaction: Any) -> bool:
        try:
            usage = interaction_usage(interaction)
            if usage is None:
                return False
            recorded = self.counter.record(*usage)
            mapped = component_feature_usage(usage[2])
            if mapped is not None:
                self.counter.record_feature(usage[0], mapped[0], mapped[1], event=False)
            return recorded
        except Exception:
            return False

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command: Any) -> None:
        # Dispatched by discord.py only when the command ran without an error.
        self.record_command(interaction, command)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        self.record_interaction(interaction)

    # -- server directory ------------------------------------------------------

    def _owns_directory(self) -> bool:
        """Only the production application writes the server directory (see the module
        docstring). A refusal is logged once per process by ``owns_stored_data``."""
        return owns_stored_data(self.bot)

    async def sync_directory(self) -> Optional[Dict[str, Any]]:
        if not self._owns_directory():
            return None
        try:
            result = await self.directory.sync(list(self.bot.guilds), ready=self.bot.is_ready())
        except Exception as exc:
            logger.warning(f"Guild directory sync failed ({type(exc).__name__})")
            return None
        if not result.get("skipped"):
            logger.info(
                f"Guild directory synced: servers={result['upserted']} "
                f"failed={result['failed']} marked_left={result['marked_left']}"
            )
        return result

    async def refresh_member_counts(self) -> int:
        """One hourly refresh: mark as left every directory server missing from a COMPLETE,
        non-empty fetch (never from a failed or partial one), then store member counts. Any
        error is logged and the loop carries on. A process that is not the production
        application fetches nothing, writes nothing and returns 0.

        A server that joins while the fetch awaits is not in Discord's list, so the marking
        skips every row written since the pass began. It runs BEFORE the counts are stored,
        because storing a count rewrites the row too, including the row of a server the bot
        is no longer in, which would otherwise look freshly written and never be marked."""
        if not self._owns_directory():
            return 0
        # Taken before the server list is gathered: a server joined while this pass awaits
        # the fetch is written after it, so it is never marked as left below.
        started = self.directory.now()
        try:
            snapshot = await fetch_member_counts(self.bot)
        except Exception as exc:
            logger.warning(f"Member count refresh failed ({type(exc).__name__})")
            return 0
        if snapshot.listed_ids is not None:
            # An unavailable server (a Discord outage) is still one the bot is in.
            still_in = set(snapshot.listed_ids) | {
                int(g.id) for g in list(getattr(self.bot, "guilds", []) or [])
                if getattr(g, "unavailable", False)
            }
            try:
                marked = await self.directory.mark_missing_as_left(
                    still_in, written_before=started)
            except Exception as exc:
                logger.warning(f"Marking departed servers failed ({type(exc).__name__})")
            else:
                if marked:
                    logger.info(f"Guild directory: servers no longer listed by Discord={marked}")
        try:
            written = await self.directory.set_member_counts(snapshot.counts)
        except Exception as exc:
            logger.warning(f"Member count refresh failed ({type(exc).__name__})")
            return 0
        logger.debug(f"Member counts refreshed: servers={written}")
        return written

    async def _directory_call(self, what: str, guild_id: Any, call) -> None:
        try:
            await call
        except Exception as exc:
            logger.warning(
                f"Guild directory {what} failed for guild_id={guild_id} ({type(exc).__name__})"
            )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # A later ready (the first is handled from cog_load): refresh the names, icons and
        # connect-time counts of the servers in the cache. Catching servers the bot was
        # removed from while disconnected is left to the hourly fetch in refresh_member_counts.
        await self.sync_directory()

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        if not self._owns_directory():
            return
        await self._directory_call("join", guild.id, self.directory.upsert(guild))

    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        # Only a new name or icon is worth a write. The count on this object is the
        # connect-time one, so it is left to the hourly refresh.
        if before.name == after.name and before.icon == after.icon:
            return
        if not self._owns_directory():
            return
        await self._directory_call(
            "update", after.id, self.directory.upsert(after, with_member_count=False)
        )

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        if not self._owns_directory():
            return
        await self._directory_call("leave", guild.id, self.directory.mark_left(guild.id))


async def setup(bot: commands.Bot):
    db = getattr(bot, "db_manager", None)
    if db is None:
        logger.warning("Usage tracking not loaded: no db_manager attached")
        return
    counter = getattr(bot, "usage_counter", None)
    if counter is None:
        counter = UsageCounter(db.get_collection_manager("usage_daily"))
        bot.usage_counter = counter
    directory = GuildDirectory(db.get_collection_manager("guild_directory"))
    await bot.add_cog(UsageTracking(bot, counter, directory))
