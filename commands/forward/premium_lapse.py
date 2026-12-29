"""Premium lapse: the grace period's record, and the one "Premium has ended" notice.

Premium is checked at use time (``GuildManager.get_premium_access`` / ``get_guild_limits``):
every premium feature keeps working while a server has premium or is inside the
PREMIUM_LAPSE_GRACE_DAYS grace period after it ended (owner ruling 2026-12-04, kept
2026-12-05), and after that the premium part simply does not run. Nothing stored is ever
switched off or rewritten, so when premium returns everything works again at once.

This cog only keeps the lapse record current and tells the server's admins once per lapse.
The record lives on the server's guild_settings document (``premium_lapse``), the lapse's
change-history entry (written once per lapse, delivered or not) carries the notice's state,
and every step is a conditional write in the master domain layer
(``GuildManager.check_premium_lapse``, ``claim_premium_lapse_notice`` and
``finish_premium_lapse_notice``), so it survives restarts, and kicking and re-inviting the
bot, and acts once however often it runs.
It is driven by a sweep every SWEEP_INTERVAL_MINUTES (the only way to notice a time-limited
grant running out, which fires no event) plus an immediate check when the premium cog
reports a change. The domain layer's premium state-change hook also records a lapse the
moment premium state is recomputed; this sweep then sends its notice.

The admins hear through the bot's existing admin-facing path - the server's own log channel,
the same one the auto-pause notice uses - and through the change history on the dashboard
(a ``premium_lapse_grace`` audit entry). A server with no log channel set, or one the bot
cannot post in, sees only the change history entry.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from commands.help.help_content import DASHBOARD_URL
from storage.bot_specific.relay import guild_manager
from storage.bot_specific.relay.guild.constants import PREMIUM_SWEEP_OVERLAP_SECONDS
from storage.bot_specific.relay.guild.guild_manager import (
    LAPSE_EXPIRED,
    LAPSE_IN_GRACE,
    LAPSE_RECORDED,
    NOTICE_DUE,
    NOTICE_GAVE_UP,
    NOTICE_NOWHERE,
    NOTICE_POSTED,
    NOTICE_RETRY,
    PremiumLapseOutcome,
)
from storage.permissions.guard import guarded
from storage.premium import SCOPE_GUILD
from storage.settings.incidents import forget_if_left
from storage.settings.permissions import LOG_CHANNEL
from utils.assets import ART_LIMIT, channel_can_attach, send_with_art

logger = logging.getLogger(__name__)

# How often every candidate server is checked. A lapse is recorded at most this long after
# premium ended (usually at once, through the premium events and the state-change hook).
SWEEP_INTERVAL_MINUTES = 30

# The outcomes that carry a lapse record whose notice may still be owed.
_RECORD_OUTCOMES = (LAPSE_RECORDED, LAPSE_IN_GRACE, LAPSE_EXPIRED)


def build_lapse_notice(
    *, grace_ends_at: int, active_rules: int, free_rules: int, free_daily: int, now_ts: int
) -> str:
    """The "Premium has ended" notice: what stops working, on which date, and that nothing
    is deleted or changed. Lists carry no blank line next to them (Discord adds its own
    spacing around a list)."""
    extra = max(int(active_rules) - int(free_rules), 0)
    ends = int(grace_ends_at)
    if ends <= now_ts:
        when = f"Premium features stopped working on <t:{ends}:F>. Until premium is renewed:"
    else:
        when = (
            f"Premium features keep working until <t:{ends}:F> (<t:{ends}:R>). "
            "After that, until premium is renewed:"
        )
    bullets = []
    if extra > 0:
        bullets.append(
            f"- Only the {free_rules} oldest active rules forward. The {extra} newest stay "
            "switched on but do not forward."
        )
    bullets.append(f"- The daily limit is {int(free_daily):,} forwarded messages.")
    bullets.append(
        "- Copies of this server's messages can carry the \"Powered by Empire of Shadows\" line."
    )
    tail = "When premium comes back, everything works again at once."
    if extra > 0:
        tail += (
            " To choose which rules keep forwarding, switch off the ones you do not need on "
            f"the dashboard: {DASHBOARD_URL}"
        )
    return (
        "This server's premium has ended. Nothing is deleted or changed: every rule and "
        "setting stays exactly as you left it.\n\n"
        + when + "\n"
        + "\n".join(bullets) + "\n"
        + tail
    )


class PremiumLapse(commands.Cog):
    """Keeps the premium-lapse record current and tells the server's admins once."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self._sweep_loop.start()

    async def cog_unload(self):
        self._sweep_loop.cancel()

    @tasks.loop(minutes=SWEEP_INTERVAL_MINUTES)
    async def _sweep_loop(self):
        try:
            await self.sweep()
        except Exception as e:
            logger.warning(f"Premium lapse sweep failed (next run retries): {e}", exc_info=True)

    @_sweep_loop.before_loop
    async def _before_sweep(self):
        await self.bot.wait_until_ready()

    # -- premium cog events: act at once instead of waiting for the next sweep ------------

    @commands.Cog.listener()
    async def on_premium_expired(self, state):
        await self._on_premium_change(state)

    @commands.Cog.listener()
    async def on_premium_revoked(self, state):
        await self._on_premium_change(state)

    @commands.Cog.listener()
    async def on_premium_granted(self, state):
        # Premium is back: the lapse record goes, and with it every expired notice.
        await self._on_premium_change(state)

    async def _on_premium_change(self, state) -> None:
        if getattr(state, "scope", None) == SCOPE_GUILD and getattr(state, "scope_id", None):
            await self.check_guild(str(state.scope_id))

    # -- the work ------------------------------------------------------------------------

    async def sweep(self) -> list[PremiumLapseOutcome]:
        """Check every server that may need it, then one check each.

        Only servers whose premium changed since the previous run (or still in a lapse's
        grace) are candidates, from the mark the previous run saved; the first run, or one
        without a usable mark, scans them all. A server whose check fails is checked again next
        run. The mark is saved only after every candidate was checked, so a sweep that
        stops halfway (or cannot save) simply looks at the same changes again."""
        started = datetime.now(timezone.utc)
        since, retry = await guild_manager.get_premium_sweep_mark(started)
        guild_ids = await guild_manager.find_premium_lapse_candidates(started, since=since)
        guild_ids += [gid for gid in retry if gid not in guild_ids]
        outcomes: list[PremiumLapseOutcome] = []
        failed: list[str] = []
        for guild_id in guild_ids:
            outcome = await self.check_guild(guild_id)
            if outcome is None:
                failed.append(str(guild_id))
            else:
                outcomes.append(outcome)
        try:
            await guild_manager.save_premium_sweep_mark(
                started - timedelta(seconds=PREMIUM_SWEEP_OVERLAP_SECONDS), failed
            )
        except Exception as e:
            logger.warning(f"Premium lapse sweep mark not saved (the next run looks at the same changes again): {e}")
        return outcomes

    async def check_guild(self, guild_id: str) -> Optional[PremiumLapseOutcome]:
        """Bring one server's lapse record and change-history entry up to date, and send its
        notice if it is still owed. One failing server never stops the sweep; a failed read
        writes nothing.

        The change-history entry is written by check_premium_lapse, once per lapse, whether
        or not the notice is ever delivered. The notice is claimed on that entry before it
        is posted, so it never goes out twice. A passing failure (Discord 5xx, rate limit,
        timeout, or anything failing before the send) leaves it owed for a later sweep, a
        bounded number of times; nowhere to post settles it at once."""
        try:
            outcome = await guild_manager.check_premium_lapse(guild_id)
        except Exception as e:
            logger.warning(f"Premium lapse check failed for guild {guild_id}: {e}", exc_info=True)
            return None
        if outcome.action not in _RECORD_OUTCOMES or not outcome.notice_due:
            return outcome
        try:
            claimed = await guild_manager.claim_premium_lapse_notice(outcome.guild_id, outcome.history_id)
        except Exception as e:
            logger.warning(f"Premium lapse notice claim failed for guild {guild_id}: {e}", exc_info=True)
            return outcome
        if not claimed:
            return outcome
        try:
            result = await self._announce(outcome)
        except Exception as e:
            logger.warning(f"Premium lapse notice failed for guild {guild_id} (tried again later): {e}", exc_info=True)
            result = NOTICE_RETRY
        try:
            state = await guild_manager.finish_premium_lapse_notice(
                outcome.guild_id, outcome.history_id, result
            )
        except Exception as e:
            logger.warning(
                f"Premium lapse notice result could not be saved for guild {guild_id} "
                f"(the notice is not sent again): {e}"
            )
            state = None
        if state == NOTICE_GAVE_UP:
            logger.warning(
                f"Premium lapse notice for guild {guild_id} not delivered after repeated "
                "failures; the change history still records the lapse."
            )
        outcome.notice_state = state
        outcome.notice_due = state == NOTICE_DUE
        return outcome

    async def _announce(self, outcome: PremiumLapseOutcome) -> str:
        """Tell the server's admins in its log channel. Returns NOTICE_POSTED,
        NOTICE_NOWHERE (nowhere in this server to post) or NOTICE_RETRY (a passing failure)."""
        ends = int(outcome.grace_ends_at or 0)
        caps = await guild_manager.get_plan_caps(outcome.guild_id)
        logger.info(
            f"Premium lapse for guild {outcome.guild_id}: {outcome.active_rules} active rules, "
            f"free cap {caps['free_rules']}, premium features run until {ends}"
        )
        embed = discord.Embed(
            title="Premium has ended",
            description=build_lapse_notice(
                grace_ends_at=ends,
                active_rules=outcome.active_rules,
                free_rules=caps["free_rules"],
                free_daily=caps["free_daily"],
                now_ts=int(datetime.now(timezone.utc).timestamp()),
            ),
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc),
        )
        return await self._post_to_log_channel(outcome.guild_id, embed)

    async def _post_to_log_channel(self, guild_id: str, embed: discord.Embed) -> str:
        """Post to the server's own log channel, if it has one in that server.

        NOTICE_NOWHERE, never retried: no log channel set, the channel is gone or not in
        this server, or the bot may not post there (403) or it no longer exists (404); one
        warning. NOTICE_RETRY: a Discord server error, a rate limit or a timeout.

        The settings are read, never created: a lapse can be noticed for a server the bot has
        left, and a default document written for it would bring back a server whose data was
        already deleted (so the departed-server purge would delete it again, endlessly). No
        document is the same answer as no log channel."""
        settings = await guild_manager.find_guild_settings(str(guild_id))
        log_channel_id = (settings or {}).get("master_log_channel_id")
        if not log_channel_id:
            return NOTICE_NOWHERE
        try:
            channel = self.bot.get_channel(int(log_channel_id))
        except (TypeError, ValueError):
            return NOTICE_NOWHERE
        if channel is None:
            logger.warning(
                f"Premium lapse notice not posted: log channel {log_channel_id} of guild "
                f"{guild_id} was not found"
            )
            return NOTICE_NOWHERE
        # get_channel finds a channel in ANY server the bot is in, so a stored id from
        # another server is never posted to (the same guard as the auto-pause notice).
        owner_guild = getattr(channel, "guild", None)
        if owner_guild is None or str(owner_guild.id) != str(guild_id):
            logger.warning(
                f"Refused premium lapse notice: log channel {log_channel_id} is not in "
                f"guild {guild_id}"
            )
            return NOTICE_NOWHERE
        try:
            # The limit crest as the thumbnail. A refusal of the send WITH the picture
            # (no Attach Files, or any other 4xx) is sent again without it inside
            # send_with_art, so only a refusal of the plain notice lands below as
            # "nowhere" (403 / 404) or "retry" (any other failure). The guard answers a 403
            # as posted.ok False, and does not send where it already sees one coming.
            posted = await guarded(
                owner_guild, LOG_CHANNEL.key,
                lambda: send_with_art(
                    channel.send, ART_LIMIT, lambda: {"embed": embed.copy()},
                    can_attach=channel_can_attach(channel),
                    guild_id=getattr(getattr(channel, "guild", None), "id", None),
                ),
                channel=channel, where="premium has ended notice",
            )
        except discord.NotFound as e:
            logger.warning(
                f"Premium lapse notice not posted: the bot cannot post in log channel "
                f"{log_channel_id} of guild {guild_id} ({e.status}); not retried"
            )
            return NOTICE_NOWHERE
        except (discord.HTTPException, asyncio.TimeoutError, OSError) as e:
            logger.warning(f"Failed to post premium lapse notice for guild {guild_id} (tried again later): {e}")
            return NOTICE_RETRY
        if not posted.ok:
            # A missing permission, found before the send or answered by Discord (403). The
            # guard recorded it, so the panel and dashboard show what the log channel lacks.
            await forget_if_left(self.bot, owner_guild, LOG_CHANNEL.key)
            logger.warning(
                f"Premium lapse notice not posted: the bot cannot post in log channel "
                f"{log_channel_id} of guild {guild_id} (missing permissions); not retried"
            )
            return NOTICE_NOWHERE
        return NOTICE_POSTED


async def setup(bot):
    await bot.add_cog(PremiumLapse(bot))
    logger.info("Premium lapse cog loaded.")
