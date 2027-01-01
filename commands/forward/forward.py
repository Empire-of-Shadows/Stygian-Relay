import asyncio
import functools
import re
import time
import discord
from collections import Counter
from discord.ext import commands
from commands.help.help_content import DASHBOARD_URL
from storage.bot_specific.relay import audit_log, guild_manager
from storage.bot_specific.relay.forwarding.rule_schema import MAX_MESSAGE_LENGTH
from storage.bot_specific.relay.guild.guild_manager import rules_within_cap
from storage.bot_specific.relay.utils import normalize_channel_id
from storage.permissions.guard import clear_incident, guarded
from storage.settings.incidents import forget_if_left
from storage.settings.permissions import (
    FORWARDING_DESTINATION,
    FORWARDING_SOURCE,
    LOG_CHANNEL,
)
from storage.settings.user_preferences import (
    FLAG_RELAY_MESSAGES,
    FLAG_SHOW_NAME,
    opted_out_of,
)
from utils.assets import ART_PAUSED, channel_can_attach, send_with_art
import logging
import random
from datetime import datetime, timedelta, timezone

# Metric keys exposed via Forwarding.get_metrics(). Centralized so the admin
# panel and the cog agree on names without stringly-typed surprises.
METRIC_FORWARDED = "forwarded"
METRIC_RATE_LIMITED = "rate_limited"
METRIC_DAILY_LIMIT_HIT = "daily_limit_hit"
METRIC_PERM_FAILURE = "perm_failure"
METRIC_OVERSIZED_FALLBACK = "oversized_fallback"
METRIC_AUTO_DEACTIVATED = "auto_deactivated"

logger = logging.getLogger(__name__)


# Pre-compiled once at module load - runs on every message in matching guilds.
_EMBEDDABLE_URL_RE = re.compile(
    r'https?://(?:[\w-]+\.)*(?:twitter|x|youtube|instagram|tiktok|reddit|github|twitch|spotify)\.(?:com|tv)/\S+'
    r'|https?://youtu\.be/\S+'
    r'|https?://\S+\.(?:jpg|jpeg|png|gif|webp|mp4|webm|mov)\b',
    re.IGNORECASE,
)

# A forwarded copy never pings anyone. The copy lands in a channel (sometimes another
# server) the mentioned member may not even be in, so a mention renders as a name only.
# Owner ruling 2026-09-13; the process-wide default still allows user pings elsewhere.
_NO_PINGS = discord.AllowedMentions.none()


@functools.lru_cache(maxsize=2048)
def _whole_word_pattern(keyword: str, case_sensitive: bool) -> re.Pattern:
    """A keyword matched as a whole word or phrase.

    Word boundaries are "not a letter, digit or underscore" on either side, so trailing
    punctuation ("giveaway!") still matches and a multi-word keyword ("free games") is
    matched as a phrase rather than compared against single words.
    """
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(r"(?<!\w)" + re.escape(keyword) + r"(?!\w)", flags)


# Per-guild concurrency cap for the background forward dispatcher.
_GUILD_CONCURRENCY = 5
# Cooldown between repeat warnings about the same broken rule.
_PERM_WARN_COOLDOWN_SECONDS = 600
# Auto-deactivate a rule after this many consecutive misconfig failures
# (missing destination, missing send_messages). Resets on the next successful
# forward through the rule.
_AUTO_DEACTIVATE_THRESHOLD = 20
# Upper bound on the per-rule tracking dicts (_perm_warn / _perm_fail). Deleted
# or rotated rule_ids would otherwise accumulate for the process lifetime; when
# over the cap we drop the oldest-inserted entries.
_MAX_TRACKED_RULES = 5000
# How long the forwarding rate and branding cooldown read from bot_settings are trusted
# before the next message re-reads them. One read per minute per process, never per message,
# and a change made in bot_settings takes effect within a minute without a restart.
_RUNTIME_CONFIG_TTL_SECONDS = 60


#: Discord's "invalid sticker sent": the bot may only send the destination server's own.
_INVALID_STICKER = 50081

_MB = 1024 * 1024
#: Discord's upload limit per file without boosts, 20 MiB since 2026-09-03. discord.py 2.7.1
#: still answers 10 MiB for those servers, so its number is never trusted below this.
_BASE_UPLOAD_LIMIT = 20 * _MB
#: All files of one copy together. Discord has no such limit; the bot holds every file in
#: memory until the copy is sent, so ten full-size files would be a gigabyte.
_MAX_COPY_BYTES = 100 * _MB

_MEDIA_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".heic", ".bmp",
    ".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi",
)


def _is_media(attachment) -> bool:
    """An image or a video, as opposed to any other file."""
    content_type = getattr(attachment, "content_type", None)
    if content_type:
        return content_type.startswith(("image/", "video/"))
    return str(getattr(attachment, "filename", "")).lower().endswith(_MEDIA_EXTENSIONS)


def _sticker_line(sticker) -> str:
    """A sticker the copy cannot carry: its image, or its name (Lottie has no image)."""
    if getattr(sticker, "format", None) == discord.StickerFormatType.lottie:
        return f"> *Sticker: {sticker.name}*"
    return f"> {sticker.url}"


def _upload_limit(guild: discord.Guild) -> int:
    """Bytes one file may have in this server, by its boost level (50 MB at 2, 100 MB at 3)."""
    return max(guild.filesize_limit, _BASE_UPLOAD_LIMIT)


def _file_size(file: discord.File) -> int:
    """Bytes in an upload, left rewound for the next send (discord.File has no size)."""
    file.fp.seek(0, 2)
    size = file.fp.tell()
    file.reset()
    return size


#: ``forward_message``'s answer when Discord took nothing, not even the short notice sent in
#: the copy's place. Truthy, so the copy is booked exactly as it always was; it only proves
#: nothing about the destination's permissions.
_NOTHING_LANDED = "nothing landed"


class DestinationForbidden(Exception):
    """Discord refused a forward send with 403 Forbidden.

    Raised at the send site and caught in ``process_rule``, the only place that
    holds the rule identity a misconfig strike needs. A permission failure on the
    real send is a misconfiguration, not a transient error - retrying it just
    fails again - so it feeds the same ``_record_rule_misconfig`` machinery as the
    pre-send send_messages gate (metric, rate-limited warning, and auto-deactivate
    plus a log-channel notice after _AUTO_DEACTIVATE_THRESHOLD strikes) instead of
    escaping as one uncaught ERROR line per message forever.
    """


class _TokenBucket:
    """Per-guild token bucket. Capacity == burst; refills at rate/sec."""

    __slots__ = ("rate", "capacity", "tokens", "last")

    def __init__(self, rate: float, capacity: float):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.last = time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


class Forwarding(commands.Cog):
    """
    Listens for messages and applies guild forwarding rules.
    """

    BRANDING_PROBABILITY = 0.20
    DAILY_WARN_COOLDOWN_MINUTES = 10

    def __init__(self, bot):
        self.bot = bot

        # Per-guild token buckets for forward rate limiting.
        self._buckets: dict[int, _TokenBucket] = {}
        self._bucket_rate: float = 10.0  # default; refreshed from bot_settings
        # Monotonic time after which the next message re-reads bot_settings. 0.0 = never read.
        self._runtime_config_refresh_at: float = 0.0
        self._branding_cooldown_minutes: int = 10  # default; refreshed from bot_settings

        # Per-guild semaphore so a noisy guild can't queue unbounded dispatch tasks.
        self._guild_sems: dict[int, asyncio.Semaphore] = {}
        # Strong refs to in-flight dispatch tasks (otherwise GC may drop them).
        self._dispatch_tasks: set[asyncio.Task] = set()
        # rule_id -> monotonic timestamp of last "missing perms" log.
        self._perm_warn: dict[str, float] = {}
        # rule_id -> consecutive misconfig failure count for auto-deactivate.
        self._perm_fail: dict[str, int] = {}
        # Per-guild + global runtime counters. Reset on bot restart by design;
        # for long-term analytics, derive from message_logs / audit_logs.
        self._metrics: dict[int, Counter] = {}
        self._metrics_global: Counter = Counter()

    async def cog_unload(self):
        # Cancel any background dispatch tasks so cog reload is clean.
        for task in list(self._dispatch_tasks):
            task.cancel()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        """Drop per-guild runtime state when the bot leaves a guild, so these
        maps track live membership rather than every guild ever seen."""
        gid = guild.id
        self._buckets.pop(gid, None)
        self._guild_sems.pop(gid, None)
        self._metrics.pop(gid, None)

    def _cap_rule_tracking(self) -> None:
        """Bound the per-rule tracking dicts so deleted/rotated rule_ids can't
        accumulate forever. dict preserves insertion order, so we evict the
        oldest keys first."""
        for d in (self._perm_warn, self._perm_fail):
            while len(d) > _MAX_TRACKED_RULES:
                d.pop(next(iter(d)), None)

    async def _ensure_runtime_config(self):
        """Load rate / branding cooldown from bot_settings, re-reading at most once per
        _RUNTIME_CONFIG_TTL_SECONDS so a change applies without a restart."""
        now = time.monotonic()
        if now < self._runtime_config_refresh_at:
            return
        # Claimed before the await, so the messages that arrive while this read is in
        # flight keep the current values instead of each starting a read of their own.
        self._runtime_config_refresh_at = now + _RUNTIME_CONFIG_TTL_SECONDS
        try:
            bot_settings = await guild_manager.db.get_collection(
                "discord_forwarding_bot", "bot_settings"
            ).find_one({"_id": "global_config"})
            if bot_settings:
                self._branding_cooldown_minutes = int(
                    bot_settings.get("branding_cooldown_minutes", 10)
                )
                self._set_bucket_rate(float(bot_settings.get("forward_rate_per_second", 10)))
        except Exception as e:
            logger.warning(f"Failed to load runtime config, keeping current values: {e}")

    def _set_bucket_rate(self, rate: float) -> None:
        """Apply a new forwarding rate to future buckets and to every live one, so a guild
        that already has a bucket does not keep the old rate until the bot restarts."""
        if rate == self._bucket_rate:
            return
        self._bucket_rate = rate
        capacity = max(rate, 1.0)
        for bucket in self._buckets.values():
            bucket.rate = rate
            bucket.capacity = capacity
            bucket.tokens = min(bucket.tokens, capacity)

    def _bucket_for(self, guild_id: int) -> _TokenBucket:
        b = self._buckets.get(guild_id)
        if b is None:
            b = _TokenBucket(rate=self._bucket_rate, capacity=max(self._bucket_rate, 1.0))
            self._buckets[guild_id] = b
        return b

    def _bump_metric(self, guild_id, key: str, n: int = 1) -> None:
        """Increment a per-guild and global counter. Cheap; safe to call hot."""
        try:
            gid = int(guild_id) if guild_id is not None else None
        except (TypeError, ValueError):
            gid = None
        if gid is not None:
            self._metrics.setdefault(gid, Counter())[key] += n
        self._metrics_global[key] += n

    def get_metrics(self, guild_id=None) -> dict:
        """
        Snapshot of forwarding metrics. Pass a guild_id (int or str) for that
        guild's counters; omit for the global aggregate. Returned dict always
        contains every metric key, defaulting to 0, so callers can format
        without `dict.get` boilerplate.
        """
        keys = (
            METRIC_FORWARDED, METRIC_RATE_LIMITED, METRIC_DAILY_LIMIT_HIT,
            METRIC_PERM_FAILURE, METRIC_OVERSIZED_FALLBACK, METRIC_AUTO_DEACTIVATED,
        )
        if guild_id is None:
            source = self._metrics_global
        else:
            try:
                gid = int(guild_id)
            except (TypeError, ValueError):
                return {k: 0 for k in keys}
            source = self._metrics.get(gid, Counter())
        return {k: int(source.get(k, 0)) for k in keys}

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        # Pins, boosts, thread openings: Discord's own lines, not something a member wrote.
        if message.is_system():
            return

        logger.debug(
            f"on_message gid={message.guild.id} ch={message.channel.id} "
            f"author={message.author.id} mid={message.id}"
        )

        # Dispatch off the listener thread - the embed-wait below can sleep
        # several seconds, and the listener should never block on it.
        task = asyncio.create_task(self._dispatch(message))
        self._dispatch_tasks.add(task)
        task.add_done_callback(self._dispatch_tasks.discard)

    async def _dispatch(self, message: discord.Message):
        guild_id = message.guild.id
        sem = self._guild_sems.get(guild_id)
        if sem is None:
            sem = asyncio.Semaphore(_GUILD_CONCURRENCY)
            self._guild_sems[guild_id] = sem
        try:
            async with sem:
                await self._process(message)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Error processing message in guild {guild_id}: {e}", exc_info=True)

    async def _process(self, message: discord.Message):
        await self._ensure_runtime_config()
        gid_str = str(message.guild.id)

        # Single cached fetch - the settings cache (60 s TTL) covers repeats.
        guild_settings = await guild_manager.get_guild_settings(gid_str)
        # A missing switch reads as ON, the same as every screen that shows it (the panel,
        # the dashboard, the overview and the member page); new servers store it ON.
        if not guild_settings.get("features", {}).get("forwarding_enabled", True):
            logger.debug(f"[{gid_str}] forwarding_enabled=False; skip mid={message.id}")
            return

        rules = guild_settings.get("rules", [])
        if not rules:
            logger.debug(f"[{gid_str}] no rules configured; skip mid={message.id}")
            return

        matching_rules = [
            r for r in rules
            if r.get("is_active") and normalize_channel_id(r.get("source_channel_id")) == message.channel.id
        ]
        if not matching_rules:
            logger.debug(
                f"[{gid_str}] no rule matches ch={message.channel.id}; "
                f"rules={[(r.get('rule_id'), r.get('is_active'), r.get('source_channel_id')) for r in rules]}"
            )
            return

        # Premium is checked here, at use time, and nothing stored is ever switched off for
        # it. Only the active rules within the cap that applies right now forward: the
        # premium cap while the server has premium or is in the grace period after it
        # lapsed, else the free cap, counting the oldest rules first. The rest stay switched
        # on, and forward again the moment premium returns or enough rules are switched off.
        # The limits come from the cached premium reading and the settings document already
        # read above, so this adds no database read per message.
        guild_limits = await guild_manager.get_guild_limits(gid_str, settings=guild_settings)
        running = {id(r) for r in rules_within_cap(rules, guild_limits["run_max_rules"])}
        within_cap = [r for r in matching_rules if id(r) in running]
        if not within_cap:
            logger.debug(
                f"[{gid_str}] {len(matching_rules)} matching rule(s) are beyond the active-rule "
                f"cap of {guild_limits['run_max_rules']}; skip mid={message.id}"
            )
            return
        matching_rules = within_cap

        logger.debug(
            f"[{gid_str}] {len(matching_rules)} rule(s) matched for ch={message.channel.id} mid={message.id}"
        )

        # Member opt-out: "do not relay my messages". Checked once a rule has actually
        # matched, so a quiet server never pays for the lookup, and before the embed
        # wait below so an opted-out member costs no sleep and no rate-limit token.
        # str() because discord.py ids are ints and every stored id is a string.
        # opted_out_of fails open - an unreadable preference store must not stop the
        # fleet forwarding.
        if await opted_out_of(message.author.id, FLAG_RELAY_MESSAGES, guild_id=message.guild.id):
            logger.debug(
                f"[{gid_str}] author={message.author.id} opted out of relaying; skip mid={message.id}"
            )
            return

        # Wait briefly for URL embeds to populate. Only matching rules pay this cost.
        waits_for_preview = not message.embeds and self._contains_embeddable_url(message.content)
        if not waits_for_preview and self._source_readable(message):
            # Permission restored: say so with the next message, not only with the next link.
            await self._close_source_failures(matching_rules, message)
        if waits_for_preview:
            source_read = False
            for delay in (2, 3, 4):
                await asyncio.sleep(delay)
                try:
                    refreshed = await message.channel.fetch_message(message.id)
                except discord.NotFound:
                    # The source message was deleted while we waited for its embed.
                    # Normal and frequent - nothing to say about it.
                    return
                except discord.Forbidden as e:
                    # Missing Read Message History in the SOURCE channel. The message goes
                    # on as the gateway delivered it, perhaps without its preview (owner
                    # ruling 2026-12-29: better than losing it), and the failure is shown.
                    logger.warning(
                        f"[{gid_str}] cannot re-read messages in source channel "
                        f"{message.channel.id} (missing read_message_history at the "
                        f"source); link-bearing messages are forwarded without waiting for a preview"
                    )
                    await self._note_source_refusal(matching_rules, message, e)
                    if self.bot.get_guild(message.guild.id) is None:
                        return  # refused because the bot was removed; its data is being deleted
                    break
                if not source_read:
                    # Read back, so the source works. A copy that lands says nothing about it.
                    source_read = True
                    await self._close_source_failures(matching_rules, message)
                # A message read back over REST carries no member data (Discord sends it
                # only with the gateway's MESSAGE_CREATE), and relay caches no members, so
                # its author is a bare User: no roles, no server nickname. Keep the member
                # the gateway delivered, or role-based author filters see no roles at all.
                if isinstance(message.author, discord.Member) and not isinstance(
                    refreshed.author, discord.Member
                ):
                    refreshed.author = message.author
                message = refreshed
                if message.embeds:
                    break

        # Only rules that would actually take this message go on. Checked before the rate
        # limit and the daily cap, so a message no rule would forward never costs a token,
        # never triggers the limit notice and is never counted as blocked.
        accepted_rules = [r for r in matching_rules if self._rule_accepts(r, message)]
        if not accepted_rules:
            logger.debug(f"[{gid_str}] no matching rule accepts mid={message.id}")
            return

        # Rate limit per guild.
        if not self._bucket_for(message.guild.id).take():
            self._bump_metric(message.guild.id, METRIC_RATE_LIMITED)
            await guild_manager.record_denial(gid_str, METRIC_RATE_LIMITED)
            logger.debug(f"Rate-limited forward for guild {gid_str}")
            return

        # Daily limit. One slot per copy is taken from today's allowance BEFORE anything is
        # sent, in one conditional write that cannot push the count past the limit, so
        # messages racing each other (up to _GUILD_CONCURRENCY per guild, plus other
        # processes) can never forward more than the limit between them. When fewer slots
        # are left than rules accept this message, the rules are served in the order they
        # are stored on the server (the order they were created, oldest first) and the rest
        # are skipped. Slots a copy did not use are handed back below. The limit is the one
        # read above for the rule cap (premium's while premium or its grace period lasts).
        daily_limit = guild_limits.get("daily_limit", 100)
        slots = await guild_manager.reserve_daily_slots(gid_str, len(accepted_rules), daily_limit)
        if slots.exhausted:
            # Every reservation attempt lost a race to other messages: the limit was not
            # shown to be reached, so no notice and no denial. This message is skipped (not
            # retried): retrying would re-enter the same contention, and a later message
            # gets a fresh reservation.
            logger.warning(
                f"Daily-limit reservation for guild {gid_str} lost every attempt to "
                f"concurrent writers; message {message.id} skipped"
            )
            return

        # Collect log entries and write them in a single insert_many at the
        # end so a source message that fans out to N rules costs one DB round
        # trip instead of N.
        log_batch: list[dict] = []
        try:
            for rule in accepted_rules:
                if len(log_batch) >= slots.granted:
                    break
                try:
                    sent = await self.process_rule(rule, message, guild_settings)
                except Exception as e:
                    # One rule's failure must not cost the message its other copies, nor
                    # the log entries of the copies already sent.
                    logger.error(
                        f"Rule {rule.get('rule_id')} failed on message {message.id} "
                        f"in guild {gid_str}: {e}",
                        exc_info=True,
                    )
                    continue
                if sent:
                    log_batch.append({
                        "guild_id": gid_str,
                        "rule_id": rule.get("rule_id"),
                        "source_channel_id": str(message.channel.id),
                        "destination_channel_id": str(rule.get("destination_channel_id")),
                        "original_message_id": str(message.id),
                        "success": True,
                        # The UTC day whose allowance paid for this copy. A copy reserved
                        # just before midnight and logged just after it is then not counted
                        # again when the next day's counter is first seeded from the logs.
                        "charged_day": slots.day,
                    })
        finally:
            # A copy that was skipped, refused or never reached (an error, or the task
            # being cancelled) gives its slot back, so only delivered copies stay counted.
            unused = slots.granted - len(log_batch)
            if unused > 0:
                await guild_manager.release_daily_slots(slots, unused)
        if log_batch:
            self._bump_metric(message.guild.id, METRIC_FORWARDED, len(log_batch))
            from commands.common.usage_tracking import record_feature
            record_feature(self.bot, message.guild.id, "relay", "forwarded", count=len(log_batch))
            await guild_manager.log_forwarded_messages(log_batch)
        # Only after every granted copy was sent (or refunded) and logged, so nothing the
        # notice does can drop a copy or skip a refund.
        if slots.granted < len(accepted_rules):
            await self._daily_limit_reached(message, guild_settings, daily_limit)

    async def _forget_if_consent_withdrawn(self, message: discord.Message, target_guild,
                                           rule_id) -> None:
        """A server that no longer allows this one's messages is not named to this one's
        admins: the failure just recorded there is taken back. The strike is not touched, and
        nothing here can stop it.

        Not asked about a server the bot has left: reading its settings would create them
        again right after they were deleted."""
        if target_guild.id == message.guild.id or self.bot.get_guild(target_guild.id) is None:
            return
        try:
            allowed = await guild_manager.is_inbound_allowed(str(target_guild.id), message.guild.id)
        except Exception as e:
            logger.warning(f"Consent of guild {target_guild.id} unreadable: {type(e).__name__}")
            return
        if not allowed:
            await clear_incident(target_guild, FORWARDING_DESTINATION.key, target=rule_id,
                                 record_guild=message.guild, defer_incidents=True)

    @staticmethod
    def _source_readable(message: discord.Message) -> bool:
        """Whether the bot may read the source channel back now, by its cached permissions (no
        request). False when they cannot be read: this only ever closes a shown failure."""
        try:
            perms = message.channel.permissions_for(message.guild.me)
            return perms.view_channel and perms.read_message_history
        except Exception as e:
            logger.debug(f"Source permissions unreadable: {type(e).__name__}")
            return False

    @staticmethod
    async def _close_source_failures(rules: list, message: discord.Message) -> None:
        """The source can be read: close these rules' failures about it. No database write for
        a rule with nothing open."""
        for rule in rules:
            await clear_incident(
                message.guild, FORWARDING_SOURCE.key, target=rule.get("rule_id"),
                record_guild=message.guild, defer_incidents=True,
            )

    async def _note_source_refusal(self, rules: list, message: discord.Message,
                                   error: discord.Forbidden) -> None:
        """Record the refused read of the source channel for every rule it affects, so the
        panel and the dashboard show it. The guard is handed the refusal that already
        happened: it names what the bot lacks there, or says Discord refused when the bot's
        own view of the channel finds nothing missing. Nothing is asked of Discord again."""
        async def _refused():
            raise error

        for rule in rules:
            await guarded(
                message.guild, FORWARDING_SOURCE.key, _refused, channel=message.channel,
                where="reading a message back for its link preview", defer_incidents=True,
                target=rule.get("rule_id"), record_guild=message.guild,
            )
            await forget_if_left(self.bot, message.guild, FORWARDING_SOURCE.key,
                                 target=rule.get("rule_id"))

    async def _daily_limit_reached(self, message: discord.Message, guild_settings: dict,
                                   daily_limit) -> None:
        """Count a message the daily limit stopped (wholly or for some of its rules) and post
        the Daily Limit Notice, at most once per DAILY_WARN_COOLDOWN_MINUTES per server."""
        gid_str = str(message.guild.id)
        self._bump_metric(message.guild.id, METRIC_DAILY_LIMIT_HIT)
        await guild_manager.record_denial(gid_str, METRIC_DAILY_LIMIT_HIT)
        if guild_settings.get("features", {}).get("notify_on_error", True):
            # One atomic claim of the cooldown: of the messages that hit the limit at the
            # same moment, exactly one wins and posts. A separate read and later stamp let
            # every racing message see "no recent notice" and each post one.
            if await guild_manager.claim_runtime_state(
                gid_str, "daily_warn", timedelta(minutes=self.DAILY_WARN_COOLDOWN_MINUTES)
            ):
                try:
                    await message.channel.send(
                        f"Daily message forwarding limit of {daily_limit} reached.", delete_after=60
                    )
                except asyncio.CancelledError:
                    # A cancellation of this message's own task is passed on (shutdown must
                    # still stop it); one raised only by the send itself is not.
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                    logger.debug(f"Daily Limit Notice send was cancelled for guild {gid_str}")
                except Exception as e:
                    # Any failure (HTTP error, timeout, anything else) only loses the notice.
                    logger.debug(f"Daily Limit Notice not posted for guild {gid_str}: {e}")

    def _rule_accepts(self, rule: dict, message: discord.Message) -> bool:
        """Whether a rule's message types, keyword/length filters and author filters let
        this message through. ``process_rule`` applies the same checks again."""
        settings = rule.get("settings", {})
        return (
            self.check_message_type(settings.get("message_types", {}), message)
            and self.check_filters(settings.get("filters", {}), message, settings.get("advanced_options", {}))
            and self.check_author_filters(settings.get("author_filters"), message)
        )

    async def _should_show_branding(self, guild_id: int) -> bool:
        """
        Probability gate, then the cooldown via runtime_state (survives restart).

        The cooldown is claimed atomically, and claiming it IS the stamp: of the copies
        that pass the probability gate at the same moment, exactly one carries the
        branding line. (A separate read here and stamp after the copy was built let racing
        copies all see "no recent branding" and all carry it.) The die is rolled first so a
        losing roll never starts a cooldown, which keeps the old odds: shown when the
        cooldown has passed AND the roll succeeds.
        """
        if random.random() >= self.BRANDING_PROBABILITY:
            return False
        return await guild_manager.claim_runtime_state(
            str(guild_id), "branding", timedelta(minutes=self._branding_cooldown_minutes)
        )

    def _contains_embeddable_url(self, content: str) -> bool:
        if not content:
            return False
        return _EMBEDDABLE_URL_RE.search(content) is not None

    async def process_rule(self, rule: dict, message: discord.Message, guild_settings: dict) -> bool:
        settings = rule.get("settings", {})
        if not self.check_message_type(settings.get("message_types", {}), message):
            return False

        if not self.check_filters(settings.get("filters", {}), message, settings.get("advanced_options", {})):
            return False

        if not self.check_author_filters(settings.get("author_filters"), message):
            return False

        destination_channel_id = normalize_channel_id(rule.get("destination_channel_id"))
        rule_id = rule.get("rule_id", "?")

        # The matching_rules filter already pinned source==message.channel,
        # so a self-referential rule is the only loop we need to guard.
        if destination_channel_id == message.channel.id:
            logger.warning(
                f"Skipping rule {rule_id}: source and destination resolve to the same channel "
                f"({destination_channel_id})."
            )
            return False

        destination_channel = self.bot.get_channel(destination_channel_id)
        if not destination_channel:
            await self._record_rule_misconfig(
                rule, guild_settings,
                f"destination channel {destination_channel_id} not found",
            )
            return False

        # Permission gate - without this, every source message produces a
        # Forbidden + log line. One warning per rule per cooldown window.
        # `me is None` covers two distinct cross-guild failure modes: the
        # bot was kicked from the destination guild, or the destination's
        # member cache hasn't been populated yet.
        target_guild = destination_channel.guild
        me = target_guild.me if target_guild else None
        if me is None:
            await self._record_rule_misconfig(
                rule, guild_settings,
                f"bot is not a member of destination guild "
                f"{getattr(target_guild, 'id', '?')} (channel {destination_channel_id})",
            )
            return False

        # The guard judges the destination in ITS server before anything below runs (from
        # discord.py's cache, no request) and does not send without View Channel and Send
        # Messages. A refusal is kept for the rule, under the rule's own server, even when it
        # happened in another one. ``clear_on_success=False``: _deliver may end without
        # posting, and only a copy that landed proves the destination works again.
        refused: list[Exception] = []

        async def _deliver():
            try:
                return await self._deliver_copy(rule, message, guild_settings, destination_channel)
            except DestinationForbidden as e:
                refused.append(e)
                raise e.__cause__  # Discord's own Forbidden, which the guard records
            except discord.Forbidden as e:
                refused.append(e)
                raise

        attempt = await guarded(
            target_guild, FORWARDING_DESTINATION.key, _deliver, channel=destination_channel,
            where="posting a copy", clear_on_success=False, defer_incidents=True,
            target=rule_id, record_guild=message.guild,
        )
        if not attempt.ok:
            await forget_if_left(self.bot, message.guild, FORWARDING_DESTINATION.key,
                                 target=rule_id, failed_in=target_guild)
            await self._forget_if_consent_withdrawn(message, target_guild, rule_id)
        if refused and not isinstance(refused[0], DestinationForbidden):
            # A refusal from one of the shortened versions: never a strike, reported by the
            # caller as before.
            raise refused[0]
        if refused:
            # Exactly the pre-send gate's outcome: record the strike and
            # report failure, so the caller writes no log_batch row and no
            # METRIC_FORWARDED for a message that never landed.
            await self._record_rule_misconfig(rule, guild_settings, str(refused[0]))
            return False
        if not attempt.ok:
            await self._record_rule_misconfig(
                rule, guild_settings,
                f"missing send_messages in destination {destination_channel_id}",
            )
            return False
        if attempt.result is False:
            # The destination server takes no copies right now, or nothing was left to post
            # (for example an image-only message on a rule with attachments and the author
            # line both off). Not a forward, and no proof that posting works.
            return False
        if attempt.result is not _NOTHING_LANDED:
            await clear_incident(
                target_guild, FORWARDING_DESTINATION.key, target=rule_id,
                record_guild=message.guild, defer_incidents=True,
            )
        # Successful forward - clear failure counter so a recovered rule
        # doesn't carry stale strikes from before the fix.
        self._perm_fail.pop(rule_id, None)

        # Lazy v3 stamp: legacy rules created before schema v3 lack
        # destination_guild_id. Backfill it now that we've resolved the
        # destination channel - fire-and-forget so the hot path stays clean.
        if not rule.get("destination_guild_id"):
            # Track the task (like the dispatch tasks) so it isn't GC'd mid-flight and
            # is cancelled on cog unload, rather than a truly untracked create_task.
            stamp_task = asyncio.create_task(
                self._stamp_destination_guild(rule_id, target_guild.id)
            )
            self._dispatch_tasks.add(stamp_task)
            stamp_task.add_done_callback(self._dispatch_tasks.discard)
        return True

    async def _deliver_copy(self, rule: dict, message: discord.Message, guild_settings: dict,
                            destination_channel):
        """The destination server's own say, the member's name choice, then the copy itself.

        ``forward_message``'s answer, or False when the destination server takes no copies:
        its forwarding is switched off (no strike), or it does not allow this server (a
        strike). Runs inside the guard, so only for a channel the bot can post in."""
        settings = rule.get("settings", {})
        rule_id = rule.get("rule_id", "?")
        target_guild = destination_channel.guild

        # Cross-guild opt-in gate. Same-guild rules bypass - destination guild
        # is the rule owner, so consent is implicit.
        if target_guild.id != message.guild.id:
            # The destination server's own Message Forwarding switch. A server that turned
            # forwarding off receives no copies either. That is the destination's choice,
            # not a broken rule: no strike, and the caller refunds the daily-limit slot.
            # The settings read is the same cached document is_inbound_allowed reads below,
            # so this costs no extra database round trip. A missing switch reads as ON.
            dest_settings = await guild_manager.get_guild_settings(str(target_guild.id))
            if not ((dest_settings or {}).get("features") or {}).get("forwarding_enabled", True):
                logger.debug(
                    f"Skipping rule {rule_id}: destination guild {target_guild.id} has "
                    f"forwarding switched off"
                )
                return False
            if not await guild_manager.is_inbound_allowed(
                str(target_guild.id), message.guild.id
            ):
                await self._record_rule_misconfig(
                    rule, guild_settings,
                    f"destination guild {target_guild.id} has not opted in to "
                    f"inbound forwards from guild {message.guild.id}",
                )
                # A failure from before names a server this one may no longer hear about.
                await self._forget_if_consent_withdrawn(message, target_guild, rule_id)
                return False

        # Member opt-out: "do not show my name on forwarded copies". Resolved once here
        # and carried down the whole send chain, so the fallback renderers below cannot
        # reintroduce the name that the quoted header just left off. Overrides the rule's
        # include_author - the member's choice beats the rule owner's formatting.
        hide_author_name = await opted_out_of(message.author.id, FLAG_SHOW_NAME, guild_id=message.guild.id)

        return await self.forward_message(
            settings.get("formatting", {}), message, destination_channel,
            hide_author_name=hide_author_name,
            include_stickers=bool(settings.get("message_types", {}).get("stickers", False)),
        )

    async def _stamp_destination_guild(self, rule_id: str, dest_guild_id: int) -> None:
        """Fire-and-forget update_rule for the lazy v3 destination_guild_id stamp."""
        try:
            await guild_manager.update_rule(rule_id, {"destination_guild_id": int(dest_guild_id)})
        except Exception as e:
            logger.debug(f"Lazy destination_guild_id stamp failed for rule {rule_id}: {e}")

    async def _record_rule_misconfig(self, rule: dict, guild_settings: dict, reason: str) -> None:
        """
        Log a misconfig (rate-limited per rule) and bump the consecutive-failure
        counter. Once the counter hits _AUTO_DEACTIVATE_THRESHOLD, soft-delete
        the rule and notify the guild's master log channel.
        """
        rule_id = rule.get("rule_id", "?")
        self._bump_metric(guild_settings.get("guild_id"), METRIC_PERM_FAILURE)
        await guild_manager.record_denial(guild_settings.get("guild_id"), METRIC_PERM_FAILURE)
        now = time.monotonic()
        last = self._perm_warn.get(rule_id, 0.0)
        if now - last >= _PERM_WARN_COOLDOWN_SECONDS:
            self._perm_warn[rule_id] = now
            logger.warning(f"Rule {rule_id}: {reason}")

        count = self._perm_fail.get(rule_id, 0) + 1
        self._perm_fail[rule_id] = count
        if count >= _AUTO_DEACTIVATE_THRESHOLD:
            await self._auto_deactivate_rule(rule, guild_settings, reason)
            self._perm_fail.pop(rule_id, None)
        self._cap_rule_tracking()

    async def _auto_deactivate_rule(self, rule: dict, guild_settings: dict, reason: str) -> None:
        """Soft-delete a chronically-broken rule and notify the guild's log channel."""
        rule_id = rule.get("rule_id", "?")
        rule_name = rule.get("rule_name") or rule_id
        try:
            ok = await guild_manager.delete_rule(rule_id)
        except Exception as e:
            logger.error(f"Auto-deactivate failed for rule {rule_id}: {e}", exc_info=True)
            return
        if not ok:
            logger.warning(f"Auto-deactivate of rule {rule_id} reported no modification")
            return
        self._bump_metric(guild_settings.get("guild_id"), METRIC_AUTO_DEACTIVATED)
        logger.warning(
            f"Rule {rule_id} auto-deactivated after "
            f"{_AUTO_DEACTIVATE_THRESHOLD} consecutive failures: {reason}"
        )
        await audit_log.log(
            "rules", str(guild_settings.get("guild_id") or ""), "system", "auto_deactivate_rule",
            {
                "rule_id": rule_id,
                "rule_name": rule.get("rule_name") or "",
                "reason": reason,
                "failures": _AUTO_DEACTIVATE_THRESHOLD,
            },
        )

        await self.post_paused_notice(
            guild_settings,
            title="Forwarding rule auto-deactivated",
            description=(
                f"Rule **{rule_name}** (`{rule_id}`) was disabled after "
                f"{_AUTO_DEACTIVATE_THRESHOLD} consecutive failures.\n\n"
                f"**Reason:** {reason}\n\n"
                "Once the destination channel or permissions are fixed, resume it "
                f"from **Forwarding rules** on the dashboard: {DASHBOARD_URL}"
            ),
        )

    async def post_paused_notice(self, guild_settings: dict, *, title: str, description: str) -> None:
        """Tell the server's log channel that the bot switched a rule off."""
        log_channel_id = guild_settings.get("master_log_channel_id")
        if not log_channel_id:
            return
        channel = self.bot.get_channel(int(log_channel_id))
        if channel is None:
            return
        # get_channel finds a channel in ANY server the bot is in, so a stored id from
        # another server must not be posted to (security fix 2026-11-21; the dashboard
        # now refuses such an id, this guards anything already stored).
        owner_guild = getattr(channel, "guild", None)
        if owner_guild is None or str(owner_guild.id) != str(guild_settings.get("guild_id")):
            logger.warning(
                f"Refused auto-deactivate notice: log channel {log_channel_id} is not in "
                f"guild {guild_settings.get('guild_id')}"
            )
            return
        try:
            embed = discord.Embed(
                title=title,
                description=description,
                color=discord.Color.orange(),
                timestamp=datetime.now(timezone.utc),
            )
            # The paused crest as the thumbnail. Sent at most once per switched-off rule (the
            # rule stops forwarding, so it stops failing), never on the failures before it;
            # without Attach Files here the notice goes out exactly as before.
            # A log channel the bot may not post in is recorded for the panel and dashboard.
            posted = await guarded(
                owner_guild, LOG_CHANNEL.key,
                lambda: send_with_art(
                    channel.send, ART_PAUSED, lambda: {"embed": embed.copy()},
                    can_attach=channel_can_attach(channel),
                    guild_id=getattr(getattr(channel, "guild", None), "id", None),
                ),
                channel=channel, where="paused rule notice", defer_incidents=True,
            )
            if not posted.ok:
                await forget_if_left(self.bot, owner_guild, LOG_CHANNEL.key)
                logger.warning(
                    f"Failed to post auto-deactivate notice to log channel {log_channel_id}: "
                    f"missing permissions"
                )
        except discord.HTTPException as e:
            logger.warning(f"Failed to post auto-deactivate notice to log channel: {e}")

    def check_message_type(self, message_types: dict, message: discord.Message) -> bool:
        if message.content and message_types.get("text", False):
            return True

        if message.attachments:
            if message_types.get("media", False) and any(map(_is_media, message.attachments)):
                return True
            if message_types.get("files", False) and not all(map(_is_media, message.attachments)):
                return True

        if message.embeds:
            if message_types.get("embeds", False):
                return True
            if message_types.get("media", False):
                for embed in message.embeds:
                    if embed.image or embed.video or embed.thumbnail:
                        return True

        if message.stickers and message_types.get("stickers", False):
            return True

        if message.content and "http" in message.content and message_types.get("links", False):
            return True

        return False

    def check_filters(self, filters: dict, message: discord.Message, advanced: dict) -> bool:
        content = message.content
        case_sensitive = advanced.get("case_sensitive", False)
        whole_word = advanced.get("whole_word_only", False)

        if not case_sensitive:
            content = content.lower()

        min_len = filters.get("min_length", 0)
        max_len = filters.get("max_length", MAX_MESSAGE_LENGTH)
        if not (min_len <= len(message.content) <= max_len):
            return False

        # Defensive cap so a runaway rule (50+ keywords, multi-KB strings) can't
        # turn message handling into O(n*m) over the firehose.
        MAX_KEYWORDS = 50
        MAX_KW_LEN = 100
        require_keywords = [str(k)[:MAX_KW_LEN] for k in filters.get("require_keywords", [])][:MAX_KEYWORDS]
        block_keywords = [str(k)[:MAX_KW_LEN] for k in filters.get("block_keywords", [])][:MAX_KEYWORDS]

        if not case_sensitive:
            require_keywords = [k.lower() for k in require_keywords]
            block_keywords = [k.lower() for k in block_keywords]

        if whole_word:
            # content and keywords are already lower-cased when matching ignores case.
            if block_keywords and any(
                _whole_word_pattern(k, case_sensitive).search(content) for k in block_keywords if k
            ):
                return False
            if require_keywords and not any(
                _whole_word_pattern(k, case_sensitive).search(content) for k in require_keywords if k
            ):
                return False
        else:
            if block_keywords and any(keyword in content for keyword in block_keywords):
                return False
            if require_keywords and not any(keyword in content for keyword in require_keywords):
                return False

        return True

    def check_author_filters(self, filters, message: discord.Message) -> bool:
        """
        Apply per-rule author allow/deny lists.

        Semantics:
        - Deny lists (users + roles) reject outright. A match in either denies.
        - Allow lists are a combined gate: if either allow_user_ids or
          allow_role_ids is non-empty, the author must match at least one
          across both lists. If both allow lists are empty, no allow gate.
          An allow list whose entries are all unusable (not an id, or the "0" a
          member's data deletion leaves) still gates: it copies nobody, never
          everybody (owner ruling 2026-12-25).
        - Missing or non-dict filters mean "no filtering" (returns True).
        """
        if not isinstance(filters, dict) or not filters:
            return True

        author_id = message.author.id
        member = message.author if isinstance(message.author, discord.Member) else None
        role_ids = {r.id for r in member.roles} if member else set()

        def _ints(seq) -> set:
            out = set()
            for x in seq or ():
                try:
                    out.add(int(x))
                except (TypeError, ValueError):
                    continue
            return out

        if author_id in _ints(filters.get("deny_user_ids")):
            return False
        if _ints(filters.get("deny_role_ids")) & role_ids:
            return False

        allow_users = _ints(filters.get("allow_user_ids"))
        allow_roles = _ints(filters.get("allow_role_ids"))
        if filters.get("allow_user_ids") or filters.get("allow_role_ids"):
            if author_id not in allow_users and not (allow_roles & role_ids):
                return False

        return True

    async def forward_as_native_style(self, formatting: dict, message: discord.Message,
                                      destination: discord.TextChannel,
                                      *, hide_author_name: bool = False,
                                      include_stickers: bool = False) -> bool | str:
        """
        Quoted-message style forwarding. Discord regenerates URL embeds in the
        quoted text, preserving video previews. Per-attachment failure reasons
        are surfaced to the user.

        ``hide_author_name`` is the member's "do not show my name" choice. It only
        suppresses the name; the link back to the original post is kept, because a copy
        with no way back to its source is worse for everyone including the member. It
        defaults to False so every existing call site behaves exactly as before.
        """
        quote_lines = []

        if formatting.get("include_author", True):
            if hide_author_name:
                quote_lines.append(f"> -# ([original post]({message.jump_url}))")
            else:
                quote_lines.append(f"> -# **{message.author.display_name}** - ([original post]({message.jump_url}))")

        if message.content:
            for line in message.content.split('\n'):
                quote_lines.append(f"> {line}")

        # Stickers. A bot may only send a sticker that belongs to the server it posts in
        # (or a standard one), so a same-server copy sends the sticker itself and a copy
        # into another server links the sticker image instead, which Discord previews.
        # Animated Lottie stickers have no image to link, so they are named.
        native_stickers: list = []
        if include_stickers:
            same_server = message.guild is not None and destination.guild.id == message.guild.id
            for sticker in list(getattr(message, "stickers", None) or [])[:3]:
                if same_server:
                    native_stickers.append(sticker)
                else:
                    quote_lines.append(_sticker_line(sticker))

        quoted_content = '\n'.join(quote_lines)

        # Prefix and suffix are the rule owner's own lines wrapped around the copy.
        # They sit OUTSIDE the quote block deliberately: inside it they would read as
        # words the original author wrote, which is the opposite of what they are for.
        # They also sit ABOVE the footnote lines appended below (attachment problems,
        # branding), because those are relay talking ABOUT the copy while these are
        # part of it.
        #
        # No mention guard is needed here: startup/bot.py constructs the bot with a
        # process-wide AllowedMentions(everyone=False, roles=False), so an @everyone
        # typed into a prefix cannot ping a destination channel.
        prefix = (formatting.get("add_prefix") or "").strip()
        suffix = (formatting.get("add_suffix") or "").strip()
        if prefix or suffix:
            # Filtered rather than concatenated: quoted_content is empty when a rule
            # has include_author off and the source message carried no text, and a
            # blank line would otherwise open or close the copy with nothing in it.
            quoted_content = '\n'.join(
                part for part in (prefix, quoted_content, suffix) if part
            )

        files_to_send = []
        # Detailed reasons per omitted attachment, surfaced to the destination.
        attachment_issues: list[str] = []

        if (formatting.get("forward_attachments", True) and message.attachments
                and not channel_can_attach(destination)):
            # Discord refuses the whole message, text and all, when a file comes without
            # this permission. The text still goes, with a line that says what is missing.
            attachment_issues.append(
                f"{len(message.attachments)} file(s): I need the Attach Files permission here"
            )
        elif formatting.get("forward_attachments", True) and message.attachments:
            # Destination dictates the upload ceiling - Discord enforces it per file,
            # regardless of source premium. A rule may only lower it.
            max_size = _upload_limit(destination.guild)
            rule_max_mb = formatting.get("max_attachment_size")
            if rule_max_mb is not None:
                max_size = min(max_size, rule_max_mb * _MB)
            allowed_types = formatting.get("allowed_attachment_types")

            candidates = []
            for attachment in message.attachments:
                if attachment.size > max_size:
                    attachment_issues.append(
                        f"`{attachment.filename}` too large ({attachment.size / _MB:.1f} MB, the limit here is {max_size / _MB:g} MB)"
                    )
                    continue
                if allowed_types and not any(
                    attachment.filename.lower().endswith(ext) for ext in allowed_types
                ):
                    attachment_issues.append(f"`{attachment.filename}` filetype not allowed")
                    continue
                candidates.append(attachment)

            running_total = 0
            for attachment in candidates:
                if running_total + attachment.size > _MAX_COPY_BYTES:
                    attachment_issues.append(
                        f"`{attachment.filename}` skipped: total attachment size cap "
                        f"({_MAX_COPY_BYTES // _MB} MB) reached"
                    )
                    continue

                try:
                    f = await attachment.to_file(spoiler=attachment.is_spoiler())
                    files_to_send.append(f)
                    running_total += attachment.size
                except discord.HTTPException as e:
                    attachment_issues.append(
                        f"`{attachment.filename}` download failed (HTTP {getattr(e, 'status', '?')})"
                    )
                except (OSError, asyncio.TimeoutError) as e:
                    attachment_issues.append(
                        f"`{attachment.filename}` download failed ({type(e).__name__})"
                    )
                except Exception as e:
                    # Unexpected - log full trace but still surface a generic line so
                    # the user sees why the attachment didn't make it.
                    logger.warning(
                        f"Unexpected error downloading {attachment.filename}: {e}",
                        exc_info=True,
                    )
                    attachment_issues.append(
                        f"`{attachment.filename}` download failed ({type(e).__name__})"
                    )

        if attachment_issues:
            # Cap the listed reasons so we don't blow Discord's 2000-char limit.
            shown = attachment_issues[:5]
            extra = len(attachment_issues) - len(shown)
            issue_text = "\n".join(f"-# • {line}" for line in shown)
            if extra > 0:
                issue_text += f"\n-# • ...and {extra} more"
            quoted_content += f"\n-# **Some attachments not forwarded:**\n{issue_text}"

        # Branding (free SOURCE guilds only, with cooldown). A premium source
        # forwards ad-free regardless of where the destination lives - the
        # rule owner pays for the suppression, not the recipient guild. Premium is
        # read at use time: the grace period after a lapse still forwards ad-free.
        # Cached premium reading plus the cached settings document: no database read.
        source_gid = message.guild.id if message.guild else destination.guild.id
        premium_active = (await guild_manager.get_premium_access(str(source_gid))).active
        if not premium_active and await self._should_show_branding(source_gid):
            # The name only, no server invite (owner, 2026-12-31).
            # No stamp here: _should_show_branding's claim already started the cooldown.
            quoted_content += "\n-# Powered by Empire of Shadows"

        if not quoted_content.strip() and not files_to_send and not native_stickers:
            # Nothing to post: Discord refuses an empty message, and the refusal used to
            # land in the generic fallback, which posted a misleading notice instead.
            return False

        send_kwargs = {}
        if native_stickers:
            send_kwargs["stickers"] = native_stickers
        try:
            landed = await self._send_with_enhanced_handling(
                destination=destination,
                message=message,
                content=quoted_content,
                files=files_to_send,
                formatting=formatting,
                hide_author_name=hide_author_name,
                **send_kwargs,
            )
        finally:
            for file in files_to_send:
                try:
                    if hasattr(file, 'close'):
                        file.close()
                except Exception as cleanup_error:
                    logger.debug(f"Error closing file handle: {cleanup_error}")
        return _NOTHING_LANDED if landed is False else True

    async def forward_message(self, formatting: dict, message: discord.Message, destination: discord.TextChannel,
                              *, hide_author_name: bool = False, include_stickers: bool = False) -> bool | str:
        """Post the copy. False when there was nothing to post, ``_NOTHING_LANDED`` when
        Discord took neither the copy nor the short notice in its place, else True."""
        return await self.forward_as_native_style(
            formatting, message, destination,
            hide_author_name=hide_author_name, include_stickers=include_stickers,
        )

    async def _send_with_enhanced_handling(self, destination: discord.TextChannel, message: discord.Message,
                                           **send_kwargs):
        """Send the copy, shortened when Discord refuses it as it is. False when not even the
        short notice could be sent; nothing in every other case."""
        formatting = send_kwargs.pop('formatting', {})
        # Popped for the same reason `formatting` is: everything left in send_kwargs is
        # splatted straight into destination.send(), which would reject an unknown kwarg.
        hide_author_name = send_kwargs.pop('hide_author_name', False)
        forward_embeds = formatting.get("forward_embeds", True)

        if message.channel.id == destination.id:
            send_kwargs["reference"] = message
            send_kwargs["mention_author"] = formatting.get("mention_author", False)

        send_kwargs["allowed_mentions"] = _NO_PINGS
        if not forward_embeds:
            # "Copy embeds" off: the copy carries no link previews.
            send_kwargs["suppress_embeds"] = True

        # Metrics key off the source guild - that's the rule owner. A premium
        # source guild forwarding into a free destination still attributes
        # oversized fallbacks to source.
        source_gid = message.guild.id if message.guild else destination.guild.id

        try:
            try:
                await destination.send(**send_kwargs)
            except discord.HTTPException as e:
                if e.code != _INVALID_STICKER or not send_kwargs.get("stickers"):
                    raise
                # A sticker from another server (members with Nitro can post those
                # anywhere). Link it, as a copy into another server does.
                lines = [_sticker_line(s) for s in send_kwargs.pop("stickers")]
                send_kwargs["content"] = "\n".join(
                    part for part in (send_kwargs.get("content"), *lines) if part
                )
                for file in send_kwargs.get("files") or []:
                    file.reset()
                await destination.send(**send_kwargs)
        except discord.Forbidden as e:
            # Deliberately BEFORE the HTTPException branch: Forbidden is a subclass
            # of it, and that branch blind-retries the send, which raises Forbidden
            # again and used to escape uncaught - no metric, no strike, no
            # auto-deactivate, just a dropped message every time forever. No retry
            # here; process_rule turns this into a misconfig strike instead.
            raise DestinationForbidden(
                f"missing permissions posting to destination {destination.id} "
                f"(Discord refused: {getattr(e, 'text', None) or e})"
            ) from e
        except discord.HTTPException as e:
            if e.code == 40005:
                self._bump_metric(source_gid, METRIC_OVERSIZED_FALLBACK)
                logger.warning(f"Payload too large for message {message.id}. Retrying without attachments.")
                send_kwargs.pop('files', None)

                content = send_kwargs.get('content', '')
                if "attachments were not forwarded" not in content.lower():
                    content += "\n\n*(Attachments were not forwarded due to size limits.)*"
                send_kwargs['content'] = content

                try:
                    await destination.send(**send_kwargs)
                except discord.HTTPException as e2:
                    logger.error(f"Failed to send forwarded message {message.id} after attachment removal: {e2}")
                    await self._send_minimal_version(
                        destination, message, formatting, hide_author_name=hide_author_name
                    )

            elif e.code == 50035:
                # 50035 = Invalid Form Body; Discord's over-length content lands here
                # ("In content: Must be 2000 or fewer in length"), NOT as a "message
                # content too long" string. The oversized handler re-checks lengths and
                # degrades gracefully if the cause was something else.
                self._bump_metric(source_gid, METRIC_OVERSIZED_FALLBACK)
                logger.error(f"Failed to send forwarded message: {e}")
                await self._handle_oversized_message(
                    destination, message, send_kwargs, formatting,
                    hide_author_name=hide_author_name,
                )

            else:
                logger.error(f"Failed to send forwarded message: {e}")
                send_kwargs.pop('reference', None)
                send_kwargs.pop('files', None)
                fallback_embeds = send_kwargs.get('embeds', [])[:1] if forward_embeds else []
                # The fallback send gets its own guard: any HTTPException it
                # raises used to escape uncaught through process_rule and die as
                # one ERROR line in _dispatch, exactly the shape the Forbidden
                # fix above closed for the primary send. If even the stripped
                # notice cannot be delivered, log it and give this message up.
                try:
                    await destination.send(
                        content=(
                            "📨 *This message could not be copied in full.* "
                            f"[View the original]({message.jump_url})"
                        ),
                        embeds=fallback_embeds,
                        allowed_mentions=_NO_PINGS,
                    )
                except discord.HTTPException as e2:
                    logger.error(
                        f"Fallback notice for message {message.id} also failed "
                        f"in destination {destination.id}: {e2}"
                    )
                    return False

    async def _handle_oversized_message(self, destination: discord.TextChannel, message: discord.Message,
                                        send_kwargs: dict, formatting: dict,
                                        *, hide_author_name: bool = False):
        content = send_kwargs.get('content', '')
        embeds = send_kwargs.get('embeds', []) if formatting.get("forward_embeds", True) else []
        files = send_kwargs.get('files', [])
        # The refused send already read every file to its end, and discord.py rewinds a
        # file only on its own retries, never at the start of a new send. Without this
        # the copies below would upload the attachments empty.
        for file in files:
            file.reset()

        if content and len(content) > 2000:
            await self._send_chunked_content(
                destination, message, content, embeds, files, formatting,
                hide_author_name=hide_author_name, stickers=send_kwargs.get("stickers"),
            )
            return

        if embeds and len(embeds) > 10:
            await self._send_reduced_embeds(destination, message, content, embeds, files, formatting)
            return

        if files and max(_file_size(f) for f in files) > _upload_limit(destination.guild):
            try:
                await self._send_compressed_files(destination, message, content, embeds, files, formatting)
                return
            except discord.HTTPException as e:
                # The file list can push the text past the length limit, and whatever
                # Discord refused the first time may still be there: post the short version.
                logger.warning(f"File-list copy of message {message.id} was refused: {e}")

        await self._send_minimal_version(
            destination, message, formatting, hide_author_name=hide_author_name
        )

    async def _send_chunked_content(self, destination: discord.TextChannel, message: discord.Message,
                                    content: str, embeds: list, files: list, formatting: dict,
                                    *, hide_author_name: bool = False, stickers: list | None = None):
        chunks = self._split_content(content, max_length=1900)

        first_chunk = chunks[0]
        if len(chunks) > 1:
            first_chunk += f"\n\n*(Message continued... {len(chunks)} parts total)*"

        extra = {"stickers": stickers} if stickers else {}
        try:
            first_message = await destination.send(
                content=first_chunk,
                embeds=embeds[:1] if embeds else [],
                files=files[:1] if files else [],
                allowed_mentions=_NO_PINGS,
                suppress_embeds=not formatting.get("forward_embeds", True),
                **extra,
            )
        except discord.HTTPException:
            await self._send_ultra_minimal(
                destination, message, formatting, hide_author_name=hide_author_name
            )
            return

        for i, chunk in enumerate(chunks[1:], 2):
            chunk_content = f"**Part {i}/{len(chunks)}:**\n{chunk}"
            if i == len(chunks):
                remaining_embeds = embeds[1:][:9]
                remaining_files = files[1:][:9]

                try:
                    await first_message.reply(
                        content=chunk_content,
                        embeds=remaining_embeds,
                        files=remaining_files,
                        mention_author=False,
                        allowed_mentions=_NO_PINGS,
                    )
                except discord.HTTPException:
                    await first_message.reply(
                        content=chunk_content + "\n\n*(Some files omitted due to size limits)*",
                        embeds=remaining_embeds,
                        mention_author=False,
                        allowed_mentions=_NO_PINGS,
                    )
            else:
                await first_message.reply(
                    content=chunk_content,
                    mention_author=False,
                    allowed_mentions=_NO_PINGS,
                )

    async def _send_reduced_embeds(self, destination: discord.TextChannel, message: discord.Message,
                                   content: str, embeds: list, files: list, formatting: dict):
        omitted_count = len(embeds) - 10
        summary_text = f"\n\n*📊 {omitted_count} additional embeds omitted*"

        try:
            await destination.send(
                content=content + summary_text,
                embeds=embeds[:10],
                files=files[:10],
                allowed_mentions=_NO_PINGS,
            )
        except discord.HTTPException:
            await destination.send(
                content=content + summary_text,
                embeds=embeds[:5],
                files=files[:3],
                allowed_mentions=_NO_PINGS,
            )

    async def _send_compressed_files(self, destination: discord.TextChannel, message: discord.Message,
                                     content: str, embeds: list, files: list, formatting: dict):
        sizes = [_file_size(f) for f in files]
        total_size = sum(sizes)
        size_mb = total_size / (1024 * 1024)

        file_summary = []
        for file, size in zip(files, sizes):
            file_mb = size / (1024 * 1024)
            file_summary.append(f"• {file.filename} ({file_mb:.1f}MB)")

        file_list = "\n".join(file_summary[:5])
        if len(files) > 5:
            file_list += f"\n• ... and {len(files) - 5} more files"

        warning_msg = (
            f"\n\n⚠️ **Files too large to forward ({size_mb:.1f}MB total):**\n"
            f"{file_list}"
        )

        await destination.send(
            content=content + warning_msg,
            embeds=embeds[:10] if formatting.get("forward_embeds", True) else [],
            allowed_mentions=_NO_PINGS,
        )

    async def _send_minimal_version(self, destination: discord.TextChannel, message: discord.Message,
                                    formatting: dict, *, hide_author_name: bool = False):
        # The size-fallback renderers name the author unconditionally - include_author
        # never reached them. A member who opted out of having their name shown must not
        # have it reappear here just because their message was too big for the normal path.
        #
        # add_prefix / add_suffix deliberately do NOT reach here, and that is not the same
        # oversight. This path exists because the payload did not fit, and it already drops
        # attachments, embeds and everything past 500 characters; adding up to 400 more
        # characters of decoration works against the only thing it is for. hide_author_name
        # is different in kind - it is a member's privacy choice, not decoration, so it has
        # to survive every degradation.
        author_info = "**Forwarded message**" if hide_author_name else f"**From {message.author.display_name}**"
        content_preview = message.content[:500] + "..." if len(message.content) > 500 else message.content

        stats = []
        if message.attachments:
            stats.append(f"{len(message.attachments)} files")
        if message.embeds:
            stats.append(f"{len(message.embeds)} embeds")
        stats_text = f" (*{', '.join(stats)}*)" if stats else ""

        minimal_content = (
            f"{author_info}{stats_text}\n"
            f"{content_preview}\n"
            f"🔗 [View Original]({message.jump_url})"
        )

        await destination.send(
            content=minimal_content,
            allowed_mentions=_NO_PINGS,
            suppress_embeds=not formatting.get("forward_embeds", True),
        )

    async def _send_ultra_minimal(self, destination: discord.TextChannel, message: discord.Message,
                                  formatting: dict, *, hide_author_name: bool = False):
        header = "📨 **Forwarded message**" if hide_author_name else (
            f"📨 **Message from {message.author.display_name}**"
        )
        ultra_minimal = (
            f"{header}\n"
            f"Content: {len(message.content)} chars"
            f"{f' | {len(message.attachments)} files' if message.attachments else ''}"
            f"{f' | {len(message.embeds)} embeds' if message.embeds else ''}\n"
            f"🔗 [View Original]({message.jump_url})"
        )

        await destination.send(content=ultra_minimal, allowed_mentions=_NO_PINGS)

    def _split_content(self, content: str, max_length: int = 1900) -> list:
        """Split a copy into parts of at most ``max_length`` characters, line by line.

        Lines are kept whole and joined with their line breaks, so the quote marker at the
        start of each line and the small-text author header stay on their own lines. (The
        old splitter rejoined every line with spaces, turning a whole part into one line of
        small text.) Only a single line longer than a part is broken, between words, and
        each piece keeps the line's quote marker.
        """
        if len(content) <= max_length:
            return [content]

        chunks: list[str] = []
        current: list[str] = []
        size = 0
        for line in content.split("\n"):
            pieces = self._split_long_line(line, max_length) if len(line) > max_length else [line]
            for piece in pieces:
                added = len(piece) + (1 if current else 0)
                if current and size + added > max_length:
                    chunks.append("\n".join(current))
                    current, size, added = [], 0, len(piece)
                current.append(piece)
                size += added
        if current:
            chunks.append("\n".join(current))
        return [chunk for chunk in chunks if chunk.strip()] or [content[:max_length]]

    @staticmethod
    def _split_long_line(line: str, max_length: int) -> list[str]:
        """Break one over-long line between words, hard-slicing a word longer than a part.
        A quoted line ("> ...") repeats its quote marker on every piece."""
        prefix = "> " if line.startswith("> ") else ""
        room = max(1, max_length - len(prefix))
        pieces: list[str] = []
        current = ""
        for word in line[len(prefix):].split(" "):
            while len(word) > room:
                if current:
                    pieces.append(current)
                    current = ""
                pieces.append(word[:room])
                word = word[room:]
            candidate = f"{current} {word}" if current else word
            if len(candidate) > room:
                pieces.append(current)
                current = word
            else:
                current = candidate
        if current:
            pieces.append(current)
        return [prefix + piece for piece in pieces]

async def setup(bot):
    await bot.add_cog(Forwarding(bot))
    logger.info("Forwarding cog loaded.")
