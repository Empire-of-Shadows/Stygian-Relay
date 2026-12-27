# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
import copy
import os
import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Dict, Any, List, Callable, Optional, Tuple
from datetime import datetime, timedelta, timezone
import logging
import pymongo
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from ..exceptions import DatabaseOperationError
from ..utils import ensure_utc
from .constants import (
    DEFAULT_BOT_SETTINGS,
    DEFAULT_GUILD_SETTINGS_TEMPLATE,
    PREMIUM_LAPSE_GRACE_SECONDS,
    PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS,
    PREMIUM_LAPSE_NOTICE_ATTEMPTS,
    PREMIUM_READ_RETRY_SECONDS,
    PREMIUM_SWEEP_MARK_ID,
)
from ..forwarding.rule_schema import CURRENT_RULE_SCHEMA_VERSION, migrate_rule, migrate_rules
from ....config.guild_config_store import GuildConfigStore
from ....error_text import describe_error, traceback_for

logger = logging.getLogger("GuildManager")


class GuildSettingsCache:
    """In-memory cache for guild settings docs with per-entry TTL."""

    def __init__(self, ttl_seconds: int = 300):
        self.ttl = ttl_seconds
        self._store: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    def get(self, guild_id: str) -> Optional[Dict[str, Any]]:
        entry = self._store.get(guild_id)
        if not entry:
            return None
        expiry, data = entry
        if time.monotonic() > expiry:
            self._store.pop(guild_id, None)
            return None
        return data

    def set(self, guild_id: str, data: Dict[str, Any]) -> None:
        self._store[guild_id] = (time.monotonic() + self.ttl, data)

    def invalidate(self, guild_id: str) -> None:
        self._store.pop(guild_id, None)

    def clear(self) -> None:
        self._store.clear()


# How many times reserve_daily_slots retries after another writer moved the counter between
# its conditional write and its re-read. Each retry is caused by a real competing write, so
# this only runs out under extreme contention, and running out grants nothing (never extra).
_RESERVE_ATTEMPTS = 8

# Reservations and refunds still running after the message that started them was cancelled
# (see reserve_daily_slots / release_daily_slots). Held here so the event loop does not
# garbage-collect them before they finish.
_DETACHED_COUNTER_WRITES: set = set()


@dataclass(frozen=True)
class DailySlots:
    """Forwarded-copy slots taken from one guild's daily allowance before sending.

    ``day`` is the UTC day the slots came from, so a refund made after midnight still goes
    back to the day that was charged.

    ``exhausted`` is True only when nothing was granted because every attempt lost a race
    to another writer while slots may still have been left. It is NOT the daily limit being
    reached, so callers must not treat it as one (no notice, no denial count).
    """

    guild_id: str
    day: str
    granted: int
    exhausted: bool = False


# Outcomes of GuildManager.check_premium_lapse.
LAPSE_NONE = "none"            # nothing to record (premium, or the server never held premium)
LAPSE_RECORDED = "recorded"    # this call recorded a new lapse
LAPSE_IN_GRACE = "in_grace"    # premium ended and its grace period is still running
LAPSE_EXPIRED = "expired"      # premium ended and its grace has run out
LAPSE_CLEARED = "cleared"      # premium is back; this call removed the lapse record


@dataclass
class PremiumLapseOutcome:
    """What one premium-lapse check found or did for a guild. Nothing in it is a change
    to the server's rules or settings: a lapse only ever writes its own record."""

    action: str
    guild_id: str
    first_seen_at: Optional[int] = None  # Unix seconds; when the bot first saw this lapse
    ended_at: Optional[int] = None       # Unix seconds; when premium ended (the grace anchor)
    grace_ends_at: Optional[int] = None  # Unix seconds
    notice_due: bool = False             # the "Premium has ended" notice for this lapse is owed
    active_rules: int = 0
    renewed: bool = False
    history_id: Any = None               # this lapse's change-history entry (audit_logs _id)
    notice_state: Optional[str] = None   # that entry's payload.notice (NOTICE_* below)


# The "Premium has ended" notice's state, kept on the lapse's change-history entry (so it
# survives kicking and re-inviting the bot): owed, being sent by one process, or settled.
NOTICE_DUE = "due"
NOTICE_SENDING = "sending"
NOTICE_POSTED = "posted"
NOTICE_NOWHERE = "nowhere"          # no log channel, or one the bot cannot post in
NOTICE_GAVE_UP = "gave_up"          # passing failures, PREMIUM_LAPSE_NOTICE_ATTEMPTS times
NOTICE_NOT_SENT = "not_sent"        # the lapse was first seen after its grace: no late post
NOTICE_RETRY = "retry"              # a send result: try again on a later sweep


# A premium reading for a server whose premium could not be read and was never read before
# in this process (a cold start during a database outage). It fails OPEN: nothing is held
# back (PremiumAccess.unknown), so an outage never stops forwarding or cuts a paying server.
_UNKNOWN_READING: Dict[str, Any] = {"unknown": True}


def _ts(value: Any) -> Optional[int]:
    value = ensure_utc(value) if isinstance(value, datetime) else None
    return int(value.timestamp()) if value is not None else None


def premium_reading_from(
    state_doc: Optional[Dict[str, Any]], records: List[Dict[str, Any]], now: datetime
) -> Dict[str, Any]:
    """The facts premium is decided from, read from the server's ``premium_state`` doc and
    its ``entitlements`` records. Cached as one value (``premium_cache``), and decided at
    use time by ``premium_access_from`` so a cached reading never outlives an expiry.

    - ``flagged`` / ``expires_at``: the stored state says premium, until ``expires_at``
      (Unix seconds, None for no end).
    - ``history``: the server has held premium. An entitlement record that ACTUALLY granted
      it for some time (``granted_span``: judged by the engine's own rule, so a record
      removed before it started, or stored already used up, is not history), or a stored
      state that says premium (it is only ever computed from an active record). A
      ``premium_state`` doc that says NOT premium is not evidence: ``recompute_state``
      upserts one for any scope, for example on an owner's revoke of a server that never
      had a grant.
    - ``ended_at``: when premium actually ended: the latest end over the records that
      granted it (``granted_span``). None when no record says. The removal time is the
      record's set-once ``deleted_at`` when it has one; only a record without it falls back
      to ``swept_at`` / ``last_updated_at``, which later writes can re-stamp (the lapse
      record and the change-history entry keep the earliest end seen, see
      ``premium_access_from``).
    - ``live`` / ``live_until``: a record that grants premium right now by itself (not
      deleted, not used up, started, not ended: the engine's ``entitlement_is_active``),
      until ``live_until`` (None: no end). Premium even when ``premium_state`` was not
      recomputed after the record was written (a stale flag never caps a paying server).
    - ``latest_grant``: the latest moment any record proves premium was granted
      (``granted_until``: a start, or a firm end). An end recorded before it belongs to an
      earlier episode, because premium was granted again after that end (a new record, or
      the same record renewed).
    - ``state_tiers`` / ``live_tiers``: the tier names the stored state lists, and those the
      live records carry, for showing the plan (``premium_plan_from``).
    """
    now = ensure_utc(now)
    now_ts = int(now.timestamp())
    state = state_doc or {}
    spans = [s for s in (granted_span(r, now_ts) for r in records or []) if s is not None]
    live = False
    live_ends: List[Optional[int]] = []
    live_tiers: List[str] = []
    for record in records or []:
        # The engine's own test (premium/state.py entitlement_is_active).
        starts = _ts(record.get("starts_at"))
        record_end = _ts(record.get("ends_at"))
        if (
            not record.get("deleted") and not record.get("consumed")
            and (starts is None or starts <= now_ts)
            and (record_end is None or record_end > now_ts)
        ):
            live = True
            live_ends.append(record_end)
            tier = record.get("tier")
            if _shown_tier(tier) and tier not in live_tiers:
                live_tiers.append(tier)
    ends = [end for _, end in spans if end is not None]
    grants = [t for t in (granted_until(r, now_ts) for r in records or []) if t is not None]
    flagged = bool(state.get("is_premium"))
    state_tiers = [t for t in (state.get("tiers") or [state.get("tier")]) if _shown_tier(t)]
    return {
        "flagged": flagged,
        "expires_at": _ts(state.get("expires_at")),
        "history": bool(spans) or flagged,
        "ended_at": max(ends) if ends else None,
        "live": live,
        "live_until": None if (not live or None in live_ends) else max(live_ends),
        "latest_grant": max(grants) if grants else None,
        "state_tiers": state_tiers,
        "live_tiers": live_tiers,
    }


def granted_span(record: Dict[str, Any], now_ts: int) -> Optional[Tuple[Optional[int], Optional[int]]]:
    """The time an entitlement record ACTUALLY granted premium, as ``(start, end)`` in Unix
    seconds, or None when it never did (yet). Judged by the engine's own rule
    (premium/state.py ``entitlement_is_active``: a record grants while it is not deleted,
    not used up, started and not ended), applied over the record's life:

    - start: its ``starts_at``, but never before the bot first stored it (``first_seen_at``,
      which the engine writes on every insert: the live upsert, the deleted insert and the
      legacy migration). A record with no ``starts_at`` (a Discord test entitlement) started
      when it was first stored. A record with neither has an unknown start: it counts as
      having granted, but opens no new episode (``granted_until``).
    - end: the earliest of its own ``ends_at`` once passed and its removal (``deleted_at``,
      else ``swept_at`` / ``last_updated_at``). None while it still grants, or when it was
      removed with no time on it.
    - never granted: not started yet; removed or ended at or before its start (removed
      before it started, or stored already removed); and a used-up (consumed) record, ever.

    A consumable never creates premium history in relay (decided 2026-12-05), whenever it
    was used up: relay uses one up right after recording it
    (commands/premium/cog.py ``_maybe_consume``) and grants nothing in exchange, so the
    moment it was live is not a premium period with a grace and a notice. Judging it by its
    ``consumed_at`` made that depend on whether the use landed in the same second. A
    record for an unmapped SKU (tier "unknown") grants like any other, because state.py
    counts every active record.
    """
    if record.get("consumed"):
        return None
    known_starts = [t for t in (_ts(record.get("starts_at")), _ts(record.get("first_seen_at"))) if t is not None]
    start = max(known_starts) if known_starts else None
    if start is not None and start > now_ts:
        return None
    ends: List[int] = []
    record_end = _ts(record.get("ends_at"))
    if record_end is not None and record_end <= now_ts:
        ends.append(record_end)
    if record.get("deleted"):
        if _ts(record.get("deleted_at")) is not None:
            ends.append(_ts(record.get("deleted_at")))
        else:
            removal = [t for t in (_ts(record.get("swept_at")), _ts(record.get("last_updated_at"))) if t is not None]
            if removal:
                ends.append(min(removal))
    end = min(ends) if ends else None
    if end is not None and start is not None and end <= start:
        return None
    return (start, end)


def granted_until(record: Dict[str, Any], now_ts: int) -> Optional[int]:
    """The latest moment this record PROVES premium was granted (Unix seconds), or None:
    its end when that end is firm (its own ``ends_at``, or the set-once ``deleted_at``),
    else its start. A removal known only from ``swept_at`` / ``last_updated_at`` is not
    firm, because later writes re-stamp those, so it proves only the start; so does a
    record still granting. None when it never granted or its start is unknown.

    A new premium episode is premium granted again after an episode's recorded end,
    however Discord shows it: a new record (a later start), or the SAME record renewed (its
    ``ends_at`` moved later, or it turned live again and was removed later, which stamps a
    new ``deleted_at``). A mere re-stamp of a record that already ended moves neither its
    ``ends_at`` nor its ``deleted_at``, so it opens no new episode."""
    span = granted_span(record, now_ts)
    if span is None:
        return None
    start, end = span
    unknown_removal = bool(record.get("deleted")) and _ts(record.get("deleted_at")) is None
    if end is not None and not unknown_removal and start is not None:
        return end
    return start


# The plain label for a premium server whose tier is not known. Never "free".
PREMIUM_TIER_LABEL = "premium"


def _shown_tier(tier: Any) -> bool:
    """A tier name worth showing: set, and neither the free nor the unknown placeholder."""
    return isinstance(tier, str) and bool(tier) and tier not in ("free", "unknown")


def premium_plan_from(reading: Dict[str, Any], now_ts: int) -> Dict[str, Any]:
    """The plan to SHOW for a server, from the same reading its limits come from, so a
    label never disagrees with what the server gets: ``premium`` is exactly
    ``premium_access_from(...).premium``. A server that is premium by the stored state shows
    the state's tiers and expiry; one that is premium by a live record alone (the state was
    not recomputed) shows that record's tier, else the plain ``PREMIUM_TIER_LABEL``, and its
    end. Never "free" while premium. ``expires_at`` is Unix seconds, None for no end."""
    premium = premium_access_from(reading, None, now_ts).premium
    if not premium:
        return {"premium": False, "tiers": [], "tier": "free", "expires_at": None}
    expires_at = reading.get("expires_at")
    by_state = bool(reading.get("flagged")) and (expires_at is None or now_ts < expires_at)
    if by_state:
        tiers = list(reading.get("state_tiers") or []) or list(reading.get("live_tiers") or [])
    else:
        tiers = list(reading.get("live_tiers") or [])
        expires_at = reading.get("live_until")
    tiers = tiers or [PREMIUM_TIER_LABEL]
    return {"premium": True, "tiers": tiers, "tier": tiers[0], "expires_at": expires_at}


def lapse_end_in_episode(ended_at: Any, latest_grant: Optional[int]) -> bool:
    """Whether an end time recorded earlier (the lapse record's, or a change-history
    entry's) belongs to the current premium episode: no premium was granted after it
    (``latest_grant``, see ``granted_until``)."""
    return ended_at is not None and (latest_grant is None or int(ended_at) >= int(latest_grant))


@dataclass(frozen=True)
class PremiumAccess:
    """Whether a server's premium features run right now, and why.

    ``premium`` is paid premium this moment. ``history`` means the server has held premium.
    ``ended_at`` is when premium ended (the grace anchor), None while no end time is known
    anywhere. ``unknown`` means premium could not be read at all; it fails open (``active``,
    no run-time cap) so an outage never holds anything back.
    """

    premium: bool
    history: bool = False
    ended_at: Optional[int] = None
    now: int = 0
    unknown: bool = False

    @property
    def grace_ends_at(self) -> Optional[int]:
        return None if self.ended_at is None else self.ended_at + PREMIUM_LAPSE_GRACE_SECONDS

    @property
    def lapsed(self) -> bool:
        """Premium was held and has ended."""
        return not self.premium and not self.unknown and self.history

    @property
    def in_grace(self) -> bool:
        """Premium ended less than the grace period ago (or ended at an instant nobody
        recorded yet, which the next lapse check records)."""
        return self.lapsed and (self.grace_ends_at is None or self.now < self.grace_ends_at)

    @property
    def expired(self) -> bool:
        """Premium ended and its grace period is over: premium features do not run."""
        return self.lapsed and not self.in_grace

    @property
    def active(self) -> bool:
        """Premium features run: paid premium, inside the grace period, or unknown."""
        return self.premium or self.in_grace or self.unknown

    @property
    def capped(self) -> bool:
        """Whether the active-rule cap applies at run time. Only to a server with premium
        history: a server that never had premium keeps forwarding every rule it has switched
        on (it simply cannot switch on more than the free cap), and an unknown state holds
        nothing back."""
        return not self.unknown and (self.premium or self.history)


def premium_access_from(reading: Dict[str, Any], lapse: Any, now_ts: int) -> PremiumAccess:
    """Decide premium at ``now_ts`` from a reading (``premium_reading_from``) and the
    server's lapse record. Pure, so the forwarder, the panel, the lapse check and the
    tests all decide the same way (the dashboard mirrors it).

    Paid: the stored state says premium and its expiry has not passed, or a record grants
    premium by itself (``live``) and its end has not passed.

    Premium ended at the latest known end: the records' ``ended_at``, the stored state's
    own expiry once passed (so a state that says premium with a past expiry and no record is
    not in grace forever), or a live record's end once passed. The lapse record's
    ``ended_at`` (the earliest end seen for this episode, kept by ``check_premium_lapse``)
    caps it: a later re-stamp of a record never moves the end, or the grace, later. It also
    stands in when no end time exists anywhere."""
    if reading.get("unknown"):
        return PremiumAccess(premium=False, now=now_ts, unknown=True)
    expires_at = reading.get("expires_at")
    flagged = bool(reading.get("flagged"))
    live, live_until = bool(reading.get("live")), reading.get("live_until")
    if (flagged and (expires_at is None or now_ts < expires_at)) or (
        live and (live_until is None or now_ts < live_until)
    ):
        return PremiumAccess(premium=True, history=True, now=now_ts)
    ends = [
        e for e in (reading.get("ended_at"), expires_at if flagged else None, live_until if live else None)
        if e is not None
    ]
    ended_at = max(ends) if ends else None
    if isinstance(lapse, dict) and lapse_end_in_episode(lapse.get("ended_at"), reading.get("latest_grant")):
        recorded = int(lapse["ended_at"])
        ended_at = recorded if ended_at is None else min(ended_at, recorded)
    return PremiumAccess(
        premium=False, history=bool(reading.get("history")), ended_at=ended_at, now=now_ts
    )


def rules_within_cap(rules: List[Dict[str, Any]], cap: Optional[int]) -> List[Dict[str, Any]]:
    """The active rules that run under an active-rule cap: the ``cap`` oldest, by
    ``created_at`` (see ``_rules_oldest_first``); every active rule when ``cap`` is None
    (no run-time cap). Returns the same dict objects, so a caller can keep its own order
    and test membership by identity."""
    active = [r for r in _rules_oldest_first(rules or []) if r.get("is_active")]
    return active if cap is None else active[:max(int(cap), 0)]


def rules_beyond_cap(rules: List[Dict[str, Any]], cap: Optional[int]) -> List[Dict[str, Any]]:
    """The active rules past an active-rule cap (the newest ones), oldest first; none when
    ``cap`` is None."""
    if cap is None:
        return []
    active = [r for r in _rules_oldest_first(rules or []) if r.get("is_active")]
    return active[max(int(cap), 0):]


def switch_on_gate(rule_id: str, max_rules: int) -> Dict[str, Any]:
    """The ``$expr`` that lets a write setting ``is_active: True`` on ``rule_id`` match only
    when it is allowed: the rule is ALREADY on as stored (an edit, never refused), or the
    OTHER active rules are under ``max_rules`` (a real off -> on change). Evaluated by
    MongoDB inside the write, so two saves cannot both pass the cap."""

    def _count(cond: Dict[str, Any]) -> Dict[str, Any]:
        return {"$size": {"$filter": {
            "input": {"$ifNull": ["$rules", []]},
            "as": "r",
            "cond": {"$and": [{"$eq": ["$$r.is_active", True]}, cond]},
        }}}

    return {"$or": [
        {"$gt": [_count({"$eq": ["$$r.rule_id", rule_id]}), 0]},
        {"$lt": [_count({"$ne": ["$$r.rule_id", rule_id]}), max_rules]},
    ]}


def _rules_oldest_first(rules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rules ordered oldest first: by ``created_at``, a rule without one counting as the
    oldest (only rules from before the field existed lack it), ties broken by stored order
    (rules are appended as they are created)."""
    floor = datetime.min.replace(tzinfo=timezone.utc)

    def key(item):
        index, rule = item
        created = rule.get("created_at")
        created = ensure_utc(created) if isinstance(created, datetime) else None
        return (created is not None, created or floor, index)

    return [rule for _, rule in sorted(enumerate(rules), key=key)]


class GuildManager:
    """
    Manages all database operations related to guilds, including settings,
    rules, and logging. It also provides an observer pattern for guild events.
    """

    def __init__(self, database_core):
        self.db = database_core
        # Observer pattern listeners: other parts of the bot can subscribe to these events.
        self._guild_join_listeners: List[Callable] = []
        self._guild_leave_listeners: List[Callable] = []

        # Guild-settings CRUD + cache go through the shared engine GuildConfigStore over the
        # guild_settings collection (hit-first manager cache + copy-on-read), replacing the old
        # hand-rolled settings cache. Built lazily via the _settings_store property because the
        # db_manager is initialized after this manager is constructed at import time.
        self._settings_store_obj: Optional[GuildConfigStore] = None
        # Premium and limits caches: hot-path reads on every forward (separate collections).
        self.premium_cache = GuildSettingsCache(ttl_seconds=300)
        self.limits_cache = GuildSettingsCache(ttl_seconds=300)
        # The last premium reading that succeeded, per guild, with no expiry. Used only when
        # a fresh read fails, so a database hiccup never makes a paying server look expired.
        # (The reading is decided at use time, so a remembered time-limited grant still ends
        # at its own expiry.)
        self._premium_last_known: Dict[str, Dict[str, Any]] = {}
        self._caps_last_known: Optional[Dict[str, int]] = None
        # After a failed read, no new read is tried before this monotonic time (per guild for
        # premium, one for the plan caps): see PREMIUM_READ_RETRY_SECONDS.
        self._premium_retry_at: Dict[str, float] = {}
        self._caps_retry_at: float = 0.0
        self._monotonic: Callable[[], float] = time.monotonic

        # Whether MongoDB supports multi-doc transactions (replica set / mongos).
        # Probed on first use; results cached.
        self._transactions_supported: Optional[bool] = None

        self.metrics = {
            "guilds_auto_configured": 0,
            "guilds_removed": 0,
            "welcome_messages_sent": 0,
            "setup_errors": 0
        }

    def add_guild_join_listener(self, callback: Callable):
        """
        Add a listener for guild join events.
        The callback will be called with the guild_id and guild_name as arguments.
        """
        self._guild_join_listeners.append(callback)
        logger.debug(f"Added guild join listener: {callback.__name__}")

    def add_guild_leave_listener(self, callback: Callable):
        """
        Add a listener for guild leave events.
        The callback will be called with the guild_id and guild_name as arguments.
        """
        self._guild_leave_listeners.append(callback)
        logger.debug(f"Added guild leave listener: {callback.__name__}")

    async def _notify_guild_join(self, guild_id: str, guild_name: str):
        """Internal method to notify all registered listeners about a guild join."""
        if not self._guild_join_listeners:
            return

        logger.info(f"Notifying {len(self._guild_join_listeners)} listeners about guild join: {guild_name} ({guild_id})")
        for listener in self._guild_join_listeners:
            try:
                if asyncio.iscoroutinefunction(listener):
                    await listener(guild_id, guild_name)
                else:
                    listener(guild_id, guild_name)
            except Exception as e:
                logger.error(f"Error in guild join listener {listener.__name__}: {describe_error(e)}", exc_info=traceback_for(e))

    async def _notify_guild_leave(self, guild_id: str, guild_name: str):
        """Internal method to notify all registered listeners about a guild leave."""
        if not self._guild_leave_listeners:
            return

        logger.info(f"Notifying {len(self._guild_leave_listeners)} listeners about guild leave: {guild_name} ({guild_id})")
        for listener in self._guild_leave_listeners:
            try:
                if asyncio.iscoroutinefunction(listener):
                    await listener(guild_id, guild_name)
                else:
                    listener(guild_id, guild_name)
            except Exception as e:
                logger.error(f"Error in guild leave listener {listener.__name__}: {describe_error(e)}", exc_info=traceback_for(e))

    async def initialize_default_settings(self):
        """
        Ensures the global bot settings document exists in the database.
        If it doesn't exist, it's created. If it exists but is missing fields
        from the default template, it's updated.
        """
        logger.info("⚙️ Initializing default bot settings...")
        bot_settings = self.db.get_collection("discord_forwarding_bot", "bot_settings")

        default_settings = DEFAULT_BOT_SETTINGS.copy()
        default_settings["_id"] = "global_config"
        default_settings["master_admin_id"] = os.getenv("BOT_OWNER_ID", "")
        default_settings["created_at"] = datetime.now(timezone.utc)
        default_settings["updated_at"] = datetime.now(timezone.utc)

        existing = await bot_settings.find_one({"_id": "global_config"})
        if not existing:
            await bot_settings.insert_one(default_settings)
            logger.info("✅ Default bot settings initialized")
        else:
            # Check for and add any missing fields from the default settings.
            update_fields = {key: value for key, value in default_settings.items() if key not in existing}
            if update_fields:
                await bot_settings.update_one(
                    {"_id": "global_config"},
                    {"$set": update_fields}
                )
                logger.info(f"✅ Updated bot settings with new fields: {list(update_fields.keys())}")
            else:
                logger.info("✅ Bot settings already exist and are up-to-date")

        await self._probe_transactions()
        await self._migrate_guild_id_field()
        await self._ensure_indexes()

    async def _ensure_indexes(self):
        """Create indexes used by hot read paths and TTL collections.

        Each index is built on its own, so one that fails (a conflicting older definition,
        a permissions problem) is logged by name and does not stop the ones after it - in
        particular the TTL indexes that keep the counter collections from growing forever.
        """
        try:
            db = self.db.db_client["discord_forwarding_bot"]
        except Exception as e:
            logger.warning(f"Failed to ensure indexes (non-fatal): database unavailable: {e}")
            return

        specs = [
            ("guild_settings", "guild_id", {"unique": True}),
            ("guild_settings", "rules.rule_id", {}),
            ("guild_settings", "rules.source_channel_id", {}),
            # Cross-guild rules reference channels that don't live in this doc's
            # `_id`; the channel-delete handler queries by destination too.
            ("guild_settings", "rules.destination_channel_id", {}),

            # message_logs: hot query (guild_id, forwarded_at) + TTL 90 days.
            ("message_logs",
             [("guild_id", pymongo.ASCENDING), ("forwarded_at", pymongo.DESCENDING)], {}),
            ("message_logs", "forwarded_at", {"expireAfterSeconds": 90 * 24 * 3600}),

            # Premium entitlement indexes are owned by PremiumManager._ensure_indexes.

            # audit_logs: query by (guild_id, created_at) + TTL 365 days.
            ("audit_logs",
             [("guild_id", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)], {}),
            ("audit_logs", "created_at", {"expireAfterSeconds": 365 * 24 * 3600}),

            # runtime_state: ephemeral key/value per guild (branding, daily_warn).
            # TTL 24h on updated_at keeps the collection lean. claim_runtime_state does not
            # depend on the unique index (its entries carry a deterministic _id); it still
            # keeps any other writer from creating a second entry for the same key.
            ("runtime_state",
             [("guild_id", pymongo.ASCENDING), ("key", pymongo.ASCENDING)], {"unique": True}),
            ("runtime_state", "updated_at", {"expireAfterSeconds": 24 * 3600}),

            # daily_counters: atomic per-(guild, day) forwarded-count buckets.
            # _id = "{guild_id}:{YYYY-MM-DD}" (already unique). expires_at TTL
            # drops yesterday's docs ~3 days after the day they cover.
            ("daily_counters", "expires_at", {"expireAfterSeconds": 0}),

            # denial_counters: per-(guild, day, reason) blocked-event buckets
            # for dashboard analytics. _id = "{guild_id}:{YYYY-MM-DD}:{reason}"
            # (already unique). expires_at TTL keeps ~90 days to line up with
            # the message_logs analytics window; the (guild_id, date) index
            # serves the dashboard's ranged reads.
            ("denial_counters", "expires_at", {"expireAfterSeconds": 0}),
            ("denial_counters",
             [("guild_id", pymongo.ASCENDING), ("date", pymongo.DESCENDING)], {}),
        ]

        failed = 0
        for collection, keys, options in specs:
            try:
                await db[collection].create_index(keys, **options)
            except Exception as e:
                failed += 1
                logger.warning(
                    f"Failed to ensure index {collection} {keys} {options} (non-fatal): {describe_error(e)}"
                )
        if failed:
            logger.warning(f"Database indexes: {failed} of {len(specs)} could not be ensured")
        else:
            logger.info("✅ Database indexes verified")

    async def _probe_transactions(self):
        """Detect whether the connected Mongo deployment supports transactions."""
        try:
            info = await self.db.db_client.admin.command("hello")
            # Replica sets advertise `setName`; sharded clusters report `msg`==`isdbgrid`.
            self._transactions_supported = bool(
                info.get("setName") or info.get("msg") == "isdbgrid"
            )
            if self._transactions_supported:
                logger.info("✅ MongoDB transactions supported")
            else:
                logger.info("ℹ️ MongoDB standalone - transactions disabled, falling back to non-atomic writes")
        except Exception as e:
            self._transactions_supported = False
            logger.warning(f"Transaction probe failed, assuming unsupported: {e}")

    def transactions_supported(self) -> bool:
        return bool(self._transactions_supported)

    async def _migrate_guild_id_field(self):
        """
        One-shot migration: legacy docs used `_id = guild_id` (mixed string /
        NumberLong types, producing duplicate docs per guild). New schema uses
        an auto ObjectId `_id` and a `guild_id: str` field. This walks any
        legacy doc lacking `guild_id`, merges duplicates by `str(_id)`, and
        rewrites them in the new shape.

        Sentinel: presence of `guild_id` field → already migrated, skip.
        Merge precedence on scalars: most-recent `updated_at` wins among
        non-null values. Rules concatenated and deduped by `rule_id` keeping
        the newest. Idempotent.
        """
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
            cursor = collection.find({"guild_id": {"$exists": False}})
            legacy: List[Dict[str, Any]] = []
            async for doc in cursor:
                legacy.append(doc)
            if not legacy:
                return

            logger.info(f"🔧 Migrating {len(legacy)} legacy guild_settings doc(s) to guild_id field…")

            groups: Dict[str, List[Dict[str, Any]]] = {}
            for doc in legacy:
                key = str(doc.get("_id"))
                groups.setdefault(key, []).append(doc)

            scalar_keys = (
                "master_log_channel_id", "manager_role_id", "guild_name",
                "is_enabled", "premium_tier", "auto_setup_complete",
            )
            dict_keys = ("features", "limits")

            def _ts(d: Dict[str, Any]) -> datetime:
                v = d.get("updated_at") or d.get("created_at")
                if isinstance(v, datetime):
                    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
                return datetime.fromtimestamp(0, tz=timezone.utc)

            merged_count = 0
            collisions = 0

            for gid_str, docs in groups.items():
                if len(docs) > 1:
                    collisions += 1
                docs_sorted = sorted(docs, key=_ts)  # oldest first; newer overwrites

                merged: Dict[str, Any] = {}
                for k in scalar_keys:
                    for d in docs_sorted:
                        v = d.get(k)
                        if v is not None:
                            merged[k] = v

                for k in dict_keys:
                    bag: Dict[str, Any] = {}
                    for d in docs_sorted:
                        sub = d.get(k) or {}
                        if isinstance(sub, dict):
                            for sk, sv in sub.items():
                                if sv is not None:
                                    bag[sk] = sv
                    if bag:
                        merged[k] = bag

                rules_by_id: Dict[str, Dict[str, Any]] = {}
                for d in docs_sorted:
                    for r in d.get("rules", []) or []:
                        rid = r.get("rule_id")
                        if not rid:
                            continue
                        prev = rules_by_id.get(rid)
                        if prev is None or _ts(r) >= _ts(prev):
                            rules_by_id[rid] = r
                merged["rules"] = list(rules_by_id.values())

                inbound: List[int] = []
                seen = set()
                for d in docs_sorted:
                    for x in d.get("inbound_allowed_guilds", []) or []:
                        try:
                            xi = int(x)
                        except (TypeError, ValueError):
                            continue
                        if xi in seen:
                            continue
                        seen.add(xi)
                        inbound.append(xi)
                merged["inbound_allowed_guilds"] = inbound

                created = [d.get("created_at") for d in docs_sorted if isinstance(d.get("created_at"), datetime)]
                updated = [d.get("updated_at") for d in docs_sorted if isinstance(d.get("updated_at"), datetime)]
                setup_d = [d.get("setup_date") for d in docs_sorted if isinstance(d.get("setup_date"), datetime)]
                now = datetime.now(timezone.utc)
                merged["created_at"] = min(created) if created else now
                merged["updated_at"] = max(updated) if updated else now
                merged["setup_date"] = min(setup_d) if setup_d else merged["created_at"]
                merged["guild_id"] = gid_str

                old_ids = [d.get("_id") for d in docs]
                merged.pop("_id", None)  # ensure a fresh _id, distinct from old_ids
                try:
                    # Insert the merged doc BEFORE deleting the originals. A crash
                    # between the two writes then leaves a recoverable duplicate (the
                    # next startup re-merges) rather than permanently losing this
                    # guild's settings, which the old delete-then-insert order risked.
                    await collection.insert_one(merged)
                    await collection.delete_many({"_id": {"$in": old_ids}})
                    merged_count += 1
                except Exception as e:
                    logger.error(f"Migration failed for guild {gid_str}: {describe_error(e)}", exc_info=traceback_for(e))

            logger.info(
                f"✅ guild_id migration complete: {merged_count} guild(s) rewritten, "
                f"{collisions} duplicate-set(s) merged"
            )
        except Exception as e:
            logger.warning(f"_migrate_guild_id_field failed (non-fatal): {describe_error(e)}", exc_info=traceback_for(e))

    async def setup_new_guild(self, guild_id: str, guild_name: str) -> Dict[str, Any]:
        """
        Sets up default settings for a new guild. If the guild already exists,
        it updates the name and ensures it's marked as auto-setup complete.
        """
        gid = str(guild_id)
        logger.info(f"🏰 Setting up default settings for new guild: {guild_name} ({gid})")
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
            existing = await collection.find_one({"guild_id": gid})

            if existing:
                logger.info(f"ℹ️ Guild {guild_name} already exists in database, ensuring it is up-to-date...")
                set_fields: Dict[str, Any] = {
                    "updated_at": datetime.now(timezone.utc),
                    "auto_setup_complete": True,
                }
                # Don't clobber a real name with the "Unknown Guild" placeholder
                # used by get_guild_settings cache-miss fallback.
                existing_name = existing.get("guild_name")
                if guild_name and guild_name != "Unknown Guild":
                    set_fields["guild_name"] = guild_name
                elif not existing_name:
                    set_fields["guild_name"] = guild_name
                await collection.update_one(
                    {"guild_id": gid},
                    {"$set": set_fields}
                )
                return await collection.find_one({"guild_id": gid})
            else:
                # A deep copy: a shallow one shared the template's nested features,
                # limits, rules and inbound_allowed_guilds objects with every new server's
                # document, so one in-memory mutation would leak into all of them.
                default_settings = copy.deepcopy(DEFAULT_GUILD_SETTINGS_TEMPLATE)
                default_settings.update({
                    "guild_id": gid,
                    "guild_name": guild_name,
                    "auto_setup_complete": True,
                    "setup_date": datetime.now(timezone.utc),
                    "created_at": datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc)
                })
                await collection.insert_one(default_settings)
                self.metrics["guilds_auto_configured"] += 1
                logger.info(f"✅ Successfully set up default settings for guild: {guild_name}")
                await self._notify_guild_join(gid, guild_name)
                return default_settings
        except Exception as e:
            self.metrics["setup_errors"] += 1
            logger.error(f"❌ Failed to set up guild {guild_name}: {describe_error(e)}")
            raise DatabaseOperationError(f"Failed to set up guild: {describe_error(e)}") from e

    @property
    def _settings_store(self) -> GuildConfigStore:
        """Lazily build the shared engine GuildConfigStore over guild_settings (the db_manager is
        initialized after this manager is constructed at import time)."""
        if self._settings_store_obj is None:
            cm = self.db.get_collection_manager("guild_settings")
            self._settings_store_obj = GuildConfigStore(cm, id_field="guild_id", cache_ttl=60)
        return self._settings_store_obj

    async def remove_guild_data(self, guild_id: str, guild_name: str) -> bool:
        """
        Removes a guild's settings document and user permissions. The rest of what is
        stored for a server is deleted by ``startup/bot.py::purge_guild_data``, which calls this.

        Returns True only when the settings document is gone. The engine store's ``delete``
        returns False both when there was nothing to delete (a server removed twice, or one
        with no settings left) and when the delete itself failed (it logs and swallows the
        error), so a False is checked against the collection: only a document still stored
        is a failure. The other steps still run either way.
        """
        gid = str(guild_id)
        logger.info(f"🗑️ Removing data for guild: {guild_name} ({gid})")
        try:
            settings_gone = True
            if not await self._settings_store.delete(gid):
                still_stored = await self.db.get_collection_manager("guild_settings").collection.find_one(
                    {"guild_id": gid}, {"_id": 1})
                settings_gone = still_stored is None
            db = self.db.db_client["discord_forwarding_bot"]
            await db["user_permissions"].delete_many({"guild_id": gid})
            await self._notify_guild_leave(gid, guild_name)
            if not settings_gone:
                logger.error(f"❌ The settings of guild {guild_name} ({gid}) are still stored after the delete")
                return False
            self.metrics["guilds_removed"] += 1
            logger.info(f"✅ Successfully removed data for guild: {guild_name}")
            return True
        except Exception as e:
            logger.error(f"❌ Failed to remove guild data for {guild_name}: {describe_error(e)}", exc_info=traceback_for(e))
            return False

    async def get_guild_settings(self, guild_id: str, use_cache: bool = True) -> Dict[str, Any]:
        """
        Get guild settings or create default if not exists. Rules nested in
        the settings doc are run through `migrate_rule` once on the cache-miss
        path so every consumer (listener, admin panel, wizard) sees the
        current schema without each call site duplicating the migration.
        """
        gid = str(guild_id)
        settings = await self._settings_store.get_doc(gid, use_cache=use_cache)
        if not settings:
            logger.info(f"Guild {gid} not found, creating default settings...")
            settings = await self.setup_new_guild(gid, "Unknown Guild")

        # Read-time rule-schema normalization wraps the store (the store returns raw docs).
        if settings is not None and isinstance(settings.get("rules"), list):
            settings["rules"] = migrate_rules(settings["rules"])
        return settings

    async def find_guild_settings(self, guild_id: str, use_cache: bool = True) -> Optional[Dict[str, Any]]:
        """The guild's settings document as stored, or None when it has none. Never creates
        one (get_guild_settings writes a default document for any guild it is asked about).

        For callers that may ask about a server the bot is no longer in (the premium-lapse
        notice): a default document written there would make a server whose data was already
        deleted look like it still holds settings, so it would be found and deleted again,
        endlessly. Rules are migrated exactly as get_guild_settings does."""
        settings = await self._settings_store.get_doc(str(guild_id), use_cache=use_cache)
        if settings is not None and isinstance(settings.get("rules"), list):
            settings["rules"] = migrate_rules(settings["rules"])
        return settings

    async def update_guild_settings(self, guild_id: str, updates: Dict[str, Any]) -> bool:
        """
        Update top-level fields in a guild's settings document.
        Invalidates the settings cache for this guild.
        """
        gid = str(guild_id)
        # Surgical $set through the engine store: it stamps updated_at and invalidates the cache.
        # upsert=False preserves the historical "update existing only" behavior.
        return await self._settings_store.update(gid, updates, upsert=False)

    async def get_all_guilds(self, batch_size: int = 500) -> List[Dict[str, Any]]:
        """
        Get all guilds that have settings in the database.

        Streams in batches to avoid loading the full collection into memory at once.
        """
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        cursor = collection.find({}).batch_size(batch_size)
        guilds: List[Dict[str, Any]] = []
        async for doc in cursor:
            guilds.append(doc)
        return guilds

    async def iter_all_guilds(self, batch_size: int = 500):
        """Async iterator over all guild settings - preferred for large deployments."""
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        cursor = collection.find({}).batch_size(batch_size)
        async for doc in cursor:
            yield doc

    async def get_all_rules(self, guild_id: str) -> List[Dict[str, Any]]:
        """Get all forwarding rules for a specific guild."""
        logger.debug(f"Fetching all forwarding rules for guild {guild_id}")
        return await self.get_guild_rules(str(guild_id))

    async def get_guild_count(self) -> int:
        """Get total number of guilds in the database."""
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        return await collection.count_documents({})

    async def get_guild_rules(self, guild_id: str) -> List[Dict[str, Any]]:
        """Get all rules for a guild, migrated to the current schema version."""
        guild_settings = await self.get_guild_settings(guild_id)
        return migrate_rules(guild_settings.get("rules", []))

    async def get_rule_by_id(self, rule_id: str) -> Optional[Dict[str, Any]]:
        """Get a specific forwarding rule by its unique ID, migrated to current schema."""
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        result = await collection.find_one({"rules.rule_id": rule_id})
        if result:
            for rule in result.get("rules", []):
                if rule.get("rule_id") == rule_id:
                    return migrate_rule(rule)
        return None

    async def find_rules_referencing_channel(
        self, channel_id: int
    ) -> List[Tuple[str, str]]:
        """
        Return ``(guild_id, rule_id)`` for every active rule whose source or
        destination is ``channel_id``. Cross-guild rules can live in a
        different guild than the channel that's just been deleted, so this
        scans every guild_settings doc - backed by indexes on
        ``rules.source_channel_id`` and ``rules.destination_channel_id``.
        """
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        cursor = collection.find(
            {
                "$or": [
                    {"rules.source_channel_id": channel_id},
                    {"rules.destination_channel_id": channel_id},
                ]
            },
            projection={"guild_id": 1, "rules": 1},
        )
        out: List[Tuple[str, str]] = []
        async for doc in cursor:
            gid = doc.get("guild_id")
            for rule in doc.get("rules", []) or []:
                if not rule.get("is_active"):
                    continue
                src = rule.get("source_channel_id")
                dst = rule.get("destination_channel_id")
                # Coerce both to int - Mongo may return BSON Long or string.
                try:
                    src_int = int(src) if src is not None else None
                    dst_int = int(dst) if dst is not None else None
                except (TypeError, ValueError):
                    continue
                if src_int == channel_id or dst_int == channel_id:
                    rule_id = rule.get("rule_id")
                    if rule_id:
                        out.append((str(gid), str(rule_id)))
        return out

    async def update_rule(self, rule_id: str, updates: Dict[str, Any]) -> bool:
        """
        Updates fields of a specific rule within a guild's `rules` array.
        Invalidates the cache for the owning guild.

        Re-activating a rule (is_active -> True) is gated by the same active-rule
        cap that add_rule enforces, so a user cannot bypass the limit by filling
        to the cap, deactivating one, adding another, then re-enabling the
        deactivated rule. Mirrors the dashboard-side guard in
        dashboard/services/rule_service.update_rule.

        Only a real off -> on change is gated, decided inside the write from the stored
        value: a rule that is already on stays editable (and can be paused) however many
        rules are on, for example on a server whose premium ended with more rules on than
        the free cap. Two saves racing to switch rules on still cannot pass the cap.
        """
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        updates["updated_at"] = datetime.now(timezone.utc)

        update_fields = {f"rules.$.{key}": value for key, value in updates.items()}

        # Resolve guild_id first so we can invalidate the right cache key (and,
        # for a re-activation, resolve that guild's rule cap).
        owner = await collection.find_one({"rules.rule_id": rule_id}, {"guild_id": 1})

        query: Dict[str, Any] = {"rules.rule_id": rule_id}
        if updates.get("is_active") is True and owner and owner.get("guild_id"):
            limits = await self.get_guild_limits(str(owner["guild_id"]))
            query["$expr"] = switch_on_gate(rule_id, int(limits["max_rules"]))

        result = await collection.update_one(query, {"$set": update_fields})
        if owner and owner.get("guild_id"):
            self._settings_store.invalidate(owner["guild_id"])
        return result.modified_count > 0

    async def delete_rule(self, rule_id: str) -> bool:
        """Soft deletes a rule by setting its `is_active` flag to False."""
        return await self.update_rule(rule_id, {"is_active": False})

    async def permanently_delete_rule(self, guild_id: str, rule_id: str) -> bool:
        """Permanently deletes a rule by removing it from the database."""
        gid = str(guild_id)
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
            result = await collection.update_one(
                {"guild_id": gid},
                {"$pull": {"rules": {"rule_id": rule_id}}}
            )
            self._settings_store.invalidate(gid)
            return result.modified_count > 0
        except Exception as e:
            logger.error(f"Error permanently deleting rule {rule_id} from guild {guild_id}: {describe_error(e)}", exc_info=traceback_for(e))
            return False

    async def log_forwarded_message(self, log_data: Dict[str, Any]):
        """Log a forwarded message for tracking and rate-limiting."""
        await self.log_forwarded_messages([log_data])

    async def log_forwarded_messages(self, entries: List[Dict[str, Any]]):
        """
        Bulk-insert forwarded-message logs and bump each guild's all-time
        ``lifetime_forwarded`` counter.

        The daily counter is NOT touched here: the forwarder charges it before
        sending, through ``reserve_daily_slots``, and refunds the copies that were
        not delivered through ``release_daily_slots``. Counting again here would
        charge every delivered copy twice.
        """
        if not entries:
            return

        logs = self.db.get_collection("discord_forwarding_bot", "message_logs")
        now = datetime.now(timezone.utc)

        # Successful entries per (guild, date) bucket, summed per guild below.
        successes: Dict[Tuple[str, str], int] = {}
        for entry in entries:
            entry.setdefault("forwarded_at", now)
            if not entry.get("success"):
                continue
            gid = entry.get("guild_id")
            if not gid:
                continue
            day_iso = entry["forwarded_at"].date().isoformat()
            successes[(gid, day_iso)] = successes.get((gid, day_iso), 0) + 1

        try:
            await logs.insert_many(entries, ordered=False)
        except Exception as e:
            # ordered=False already lets Mongo skip duplicates / per-doc errors;
            # any exception here is a connectivity-class failure worth logging
            # but not raising - forwarding shouldn't fail because the audit log did.
            logger.warning(f"log_forwarded_messages insert_many failed: {describe_error(e)}")
            return

        if not successes:
            return

        # Persistent all-time counter per guild. `guild_settings` has no TTL, so
        # this outlives the 90-day message_logs and 3-day daily_counters windows
        # and is the only reliable source for an all-time forwarded total. On the
        # first bump for a guild we seed it from the currently-visible history (a
        # floor - anything older than the message_logs TTL is already gone), then
        # it grows exactly from there.
        guild_totals: Dict[str, int] = {}
        for (gid, _day), delta in successes.items():
            guild_totals[gid] = guild_totals.get(gid, 0) + delta

        settings_coll = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        for gid, delta in guild_totals.items():
            seeded_counter = {"guild_id": gid, "lifetime_forwarded": {"$exists": True}}
            try:
                # Steady state: one atomic write. The filter only matches a doc that
                # already carries the counter, so a doc without it is never started
                # from zero by an increment.
                res = await settings_coll.update_one(
                    seeded_counter, {"$inc": {"lifetime_forwarded": delta}}
                )
                if res.matched_count:
                    continue
                # First bump for this guild, or no settings doc at all. `logs` already
                # holds this batch (inserted above), so the seed count includes it -
                # set, don't also increment.
                seed = await logs.count_documents({"guild_id": gid, "success": True})
                res = await settings_coll.update_one(
                    {"guild_id": gid, "lifetime_forwarded": {"$exists": False}},
                    {"$set": {"lifetime_forwarded": seed}},
                )
                if res.matched_count:
                    continue
                # Either a concurrent writer seeded between the two writes above (count
                # this batch on top of its seed) or there is no settings doc to attach
                # the counter to (this matches nothing and nothing is created).
                await settings_coll.update_one(
                    seeded_counter, {"$inc": {"lifetime_forwarded": delta}}
                )
            except Exception as e:
                logger.warning(f"lifetime_forwarded update failed for {gid}: {describe_error(e)}")

    async def record_denial(self, guild_id: str, reason: str, delta: int = 1) -> None:
        """
        Bump the per-(guild, UTC day, reason) blocked-event counter that backs
        the dashboard's denial analytics.

        Denials are counts, not per-event documents: rate-limit and daily-limit
        rejections can fire on every message once a guild is over its cap, so a
        single ``$inc`` upsert per (guild, day, reason) keeps the write cost flat
        no matter the volume. Safe under concurrency for the same reason
        ``daily_counters`` is. It is best-effort telemetry: it swallows all
        errors so a blocked message never fails to be *blocked* because the
        analytics write did.
        """
        gid = str(guild_id) if guild_id else ""
        if not gid or delta <= 0:
            return
        now = datetime.now(timezone.utc)
        day_iso = now.date().isoformat()
        day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        counters = self.db.get_collection("discord_forwarding_bot", "denial_counters")
        try:
            await counters.update_one(
                {"_id": f"{gid}:{day_iso}:{reason}"},
                {
                    "$inc": {"count": delta},
                    "$setOnInsert": {
                        "guild_id": gid,
                        "date": day_iso,
                        "reason": reason,
                        # Retained ~90 days to match the message_logs TTL so the
                        # forwarded and blocked series cover the same window.
                        "expires_at": day_start + timedelta(days=90),
                    },
                },
                upsert=True,
            )
        except Exception as e:
            logger.warning(f"denial_counters update failed for {gid}/{reason}: {describe_error(e)}")

    async def get_daily_message_count(self, guild_id: str, date: datetime = None) -> int:
        """
        Daily forwarded-count for a guild, served from `daily_counters`.

        On first read for a (guild, day) the counter doc may not exist yet
        (e.g. fresh deploy with prior message_logs from earlier today). In
        that case we seed the doc from message_logs once via `$max` so an
        existing $inc-driven count from another process can't be clobbered.
        """
        today = (date or datetime.now(timezone.utc)).date()
        day_iso = today.isoformat()
        key = f"{guild_id}:{day_iso}"
        counters = self.db.get_collection("discord_forwarding_bot", "daily_counters")

        doc = await counters.find_one({"_id": key})
        if doc:
            return int(doc.get("count", 0))

        # Cold path: backfill from message_logs so a bot restart mid-day
        # doesn't reset the user-visible quota. A copy whose slot was reserved
        # just before midnight can be logged just after it; its entry carries
        # the day that was charged (`charged_day`), so it is not counted again
        # here. Entries without the field (older ones) count by forwarded_at.
        start_of_day = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
        logs = self.db.get_collection("discord_forwarding_bot", "message_logs")
        seeded = await logs.count_documents({
            "guild_id": guild_id,
            "forwarded_at": {"$gte": start_of_day},
            "success": True,
            "$or": [{"charged_day": {"$exists": False}}, {"charged_day": day_iso}],
        })
        try:
            await counters.update_one(
                {"_id": key},
                {
                    "$max": {"count": seeded},
                    "$setOnInsert": {
                        "guild_id": guild_id,
                        "date": day_iso,
                        "expires_at": start_of_day + timedelta(days=3),
                    },
                },
                upsert=True,
            )
        except Exception as e:
            logger.warning(f"daily_counters seed failed for {key}: {describe_error(e)}")
            return seeded

        # Re-read in case a concurrent $inc raced our seed and produced a
        # higher count.
        doc = await counters.find_one({"_id": key})
        return int(doc.get("count", seeded)) if doc else seeded

    async def reserve_daily_slots(
        self, guild_id: str, wanted: int, daily_limit: int, *, now: datetime = None
    ) -> DailySlots:
        """
        Take up to ``wanted`` forwarded-copy slots from today's allowance BEFORE sending.

        Each attempt is one conditional ``$inc``: it matches only while
        ``count + take <= daily_limit``, so the stored count can never be pushed past the
        limit by this method, whatever runs alongside it. When the full ``wanted`` does not
        fit, the remaining allowance is read back and taken instead (a partial grant), so a
        message matching more rules than are left still forwards to as many as fit.

        The steady state is ONE round trip (the first conditional write succeeds). The
        write never upserts: a missing day document is first seeded from message_logs by
        ``get_daily_message_count`` (the same first-of-day seed as before), so concurrent
        upserts racing a conditional filter cannot raise a duplicate key here.

        Slots that end up unused (a copy that was skipped or failed) must be handed back
        with ``release_daily_slots``.

        Cancellation: the reservation runs shielded. If the caller is cancelled while a
        conditional ``$inc`` is in flight, the write still finishes, its result is still
        read, and whatever it granted is handed straight back - so a cancelled message
        never leaves slots charged that nobody will use or refund.

        Running out of attempts (every one lost a race to another writer) returns
        ``granted=0`` with ``exhausted=True``, which is not the limit being reached.
        """
        task = asyncio.ensure_future(
            self._reserve_daily_slots(guild_id, wanted, daily_limit, now=now)
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            _DETACHED_COUNTER_WRITES.add(task)
            task.add_done_callback(self._refund_detached_reservation)
            raise

    def _refund_detached_reservation(self, task: "asyncio.Future") -> None:
        """Done-callback of a reservation whose caller was cancelled: hand back every slot
        it granted, since the cancelled caller will never send those copies."""
        _DETACHED_COUNTER_WRITES.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.warning(f"daily_counters reservation failed after its message was cancelled: "
                           f"{describe_error(error)}")
            return
        slots = task.result()
        if slots.granted > 0:
            refund = asyncio.ensure_future(self.release_daily_slots(slots, slots.granted))
            _DETACHED_COUNTER_WRITES.add(refund)
            refund.add_done_callback(_DETACHED_COUNTER_WRITES.discard)

    async def _reserve_daily_slots(
        self, guild_id: str, wanted: int, daily_limit: int, *, now: datetime = None
    ) -> DailySlots:
        """The reservation itself; see ``reserve_daily_slots``."""
        gid = str(guild_id)
        today = (now or datetime.now(timezone.utc)).date()
        day_iso = today.isoformat()
        key = f"{gid}:{day_iso}"
        limit = int(daily_limit)
        wanted = int(wanted)
        counters = self.db.get_collection("discord_forwarding_bot", "daily_counters")

        take = min(wanted, limit)
        for _ in range(_RESERVE_ATTEMPTS):
            if take <= 0:
                # The limit is reached (or nothing was asked for).
                return DailySlots(guild_id=gid, day=day_iso, granted=0)
            doc = await counters.find_one_and_update(
                {"_id": key, "count": {"$lte": limit - take}},
                {"$inc": {"count": take}},
                projection={"count": 1},
                return_document=ReturnDocument.AFTER,
            )
            if doc is not None:
                return DailySlots(guild_id=gid, day=day_iso, granted=take)
            # No match: either today's document does not exist yet, or fewer than `take`
            # slots are left. Read which, then try again with what is actually left.
            current = await counters.find_one({"_id": key}, {"count": 1})
            if current is None:
                await self.get_daily_message_count(
                    gid, date=datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
                )
                continue
            take = min(wanted, limit - int(current.get("count", 0)))
        if take <= 0:
            # The last re-read showed the limit reached.
            return DailySlots(guild_id=gid, day=day_iso, granted=0)
        # Every attempt lost a race while slots may still be left: nothing was granted,
        # but the limit was not shown to be reached either.
        return DailySlots(guild_id=gid, day=day_iso, granted=0, exhausted=True)

    async def release_daily_slots(self, slots: DailySlots, count: int) -> None:
        """Hand back ``count`` reserved slots that were not used (never more than were
        granted, never below zero). Best effort: a failed refund leaves the guild charged
        for a copy it did not get, which can only under-deliver, never exceed the limit.

        Runs shielded like the reservation: it is usually awaited from a ``finally`` on the
        way out of a cancelled message, and a second cancellation there must not drop the
        refund half-way."""
        n = min(int(count), int(slots.granted))
        if n <= 0:
            return
        task = asyncio.ensure_future(self._release_daily_slots(slots, n))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            _DETACHED_COUNTER_WRITES.add(task)
            task.add_done_callback(_DETACHED_COUNTER_WRITES.discard)
            raise

    async def _release_daily_slots(self, slots: DailySlots, n: int) -> None:
        """The refund itself; see ``release_daily_slots``."""
        counters = self.db.get_collection("discord_forwarding_bot", "daily_counters")
        try:
            await counters.update_one(
                {"_id": f"{slots.guild_id}:{slots.day}", "count": {"$gte": n}},
                {"$inc": {"count": -n}},
            )
        except Exception as e:
            logger.warning(
                f"daily_counters refund of {n} failed for {slots.guild_id}:{slots.day}: {describe_error(e)}"
            )

    async def is_premium_guild(self, guild_id: str, use_cache: bool = True) -> bool:
        """Check if a guild is premium, from the entitlement-derived ``premium_state`` doc.

        Premium is owned by ``PremiumManager`` (the ``entitlements`` -> ``premium_state`` fold);
        this reader keys off that doc so a lifetime/manual grant and a live Discord entitlement
        answer identically. Expiry is re-checked here so a time-limited grant that lapsed since
        the last recompute reports free without waiting for the next reconcile.
        """
        reading = await self._premium_reading(guild_id, use_cache=use_cache)
        now_ts = int(datetime.now(timezone.utc).timestamp())
        return premium_access_from(reading, None, now_ts).premium

    async def _read_premium_facts(self, guild_id: str, now: datetime) -> Dict[str, Any]:
        """One uncached premium reading (``premium_reading_from``): the guild's
        ``premium_state`` doc and its entitlement records. Raises when either read fails."""
        gid = str(guild_id)
        state_doc = await self.db.get_collection("discord_forwarding_bot", "premium_state").find_one(
            {"_id": f"guild:{gid}"}
        )
        records = [
            r async for r in self.db.get_collection("discord_forwarding_bot", "entitlements").find(
                {"scope": "guild", "scope_id": gid}
            )
        ]
        return premium_reading_from(state_doc, records, now)

    async def _premium_reading(self, guild_id: str, use_cache: bool = True) -> Dict[str, Any]:
        """The guild's premium reading (``premium_reading_from``), cached for 5 minutes
        (``premium_cache``, dropped on every premium change through ``_invalidate_premium``).
        Decided at use time by ``premium_access_from``.

        Fails safe: when the read fails, the last reading that succeeded is used (logged),
        so a database hiccup never turns a paying server's premium features off. With no
        earlier reading (a cold start with the database down) the "unknown" reading is used,
        which holds nothing back (``PremiumAccess.unknown``) and records nothing. Either way
        no new read is tried for PREMIUM_READ_RETRY_SECONDS, so an outage costs one slow
        read per guild per interval instead of one per message.
        """
        gid = str(guild_id)
        if use_cache:
            cached = self.premium_cache.get(gid)
            if cached is not None:
                return cached
        fallback = self._premium_last_known.get(gid) or dict(_UNKNOWN_READING)
        if self._monotonic() < self._premium_retry_at.get(gid, 0.0):
            return fallback
        try:
            reading = await self._read_premium_facts(gid, datetime.now(timezone.utc))
        except Exception as e:
            self._premium_retry_at[gid] = self._monotonic() + PREMIUM_READ_RETRY_SECONDS
            logger.warning(
                f"Premium read failed for guild {gid}, using the "
                f"{'last known' if 'unknown' not in fallback else 'unknown (nothing held back)'} "
                f"state for {PREMIUM_READ_RETRY_SECONDS}s: {describe_error(e)}",
                exc_info=traceback_for(e),
            )
            return fallback
        self._premium_retry_at.pop(gid, None)
        self.premium_cache.set(gid, reading)
        self._premium_last_known[gid] = reading
        return reading

    async def get_premium_plan(self, guild_id: str, *, use_cache: bool = True) -> Dict[str, Any]:
        """The plan to show for this server (``premium_plan_from``): ``premium``, ``tiers``,
        ``tier``, ``expires_at`` (Unix seconds or None), from the same cached reading its
        limits come from. Every label and tier the bot shows reads this."""
        reading = await self._premium_reading(str(guild_id), use_cache=use_cache)
        return premium_plan_from(reading, int(datetime.now(timezone.utc).timestamp()))

    async def get_premium_state(self, guild_id: str) -> Optional[Dict[str, Any]]:
        """Return the derived ``premium_state`` doc for a guild (None if it never went premium)."""
        return await self.db.get_collection("discord_forwarding_bot", "premium_state").find_one(
            {"_id": f"guild:{str(guild_id)}"}
        )

    async def get_premium_access(
        self, guild_id: str, *, settings: Optional[Dict[str, Any]] = None,
        use_cache: bool = True, now: datetime = None,
    ) -> PremiumAccess:
        """Whether this server's premium features run right now (paid, or in the grace
        period after premium ended). No database read beyond the cached premium reading and
        the server's settings document (only its lapse record is used, and only when no end
        time is known anywhere else): pass ``settings`` when the caller already holds it (the
        forwarder does), otherwise it comes from the settings cache."""
        gid = str(guild_id)
        reading = await self._premium_reading(gid, use_cache=use_cache)
        if settings is None:
            settings = await self._settings_store.get_doc(gid, use_cache=use_cache)
        now_ts = int((now or datetime.now(timezone.utc)).timestamp())
        return premium_access_from(reading, (settings or {}).get("premium_lapse"), now_ts)

    async def get_plan_caps(self, guild_id: str = "", use_cache: bool = True) -> Dict[str, int]:
        """Both plans' caps from bot_settings: ``free_rules``, ``premium_rules``,
        ``free_daily``, ``premium_daily``. Missing keys fall back to the defaults this bot
        writes into global_config itself, so every page advertises the cap it enforces.

        Cached per guild for 5 minutes (``limits_cache``). A failed read falls back to the
        last caps read successfully, and with none to those defaults (so an outage never
        stops forwarding); either way no new read is tried for PREMIUM_READ_RETRY_SECONDS."""
        key = str(guild_id)
        if use_cache:
            cached = self.limits_cache.get(key)
            if cached is not None:
                return cached
        doc: Optional[Dict[str, Any]] = None
        if self._monotonic() < self._caps_retry_at:
            if self._caps_last_known is not None:
                return self._caps_last_known
            doc = {}
        else:
            try:
                doc = await self.db.get_collection(
                    "discord_forwarding_bot", "bot_settings"
                ).find_one({"_id": "global_config"})
            except Exception as e:
                self._caps_retry_at = self._monotonic() + PREMIUM_READ_RETRY_SECONDS
                logger.warning(
                    f"bot_settings read failed, using the "
                    f"{'last known' if self._caps_last_known is not None else 'default'} plan caps "
                    f"for {PREMIUM_READ_RETRY_SECONDS}s: {describe_error(e)}"
                )
                if self._caps_last_known is not None:
                    return self._caps_last_known
                doc = {}
            else:
                self._caps_retry_at = 0.0
        read_ok = self._caps_retry_at == 0.0
        doc = doc or {}

        def _cap(name: str) -> int:
            return int(doc.get(name, DEFAULT_BOT_SETTINGS[name]))

        caps = {
            "free_rules": _cap("max_rules_per_guild"),
            "premium_rules": _cap("max_rules_premium"),
            "free_daily": _cap("free_tier_daily_limit"),
            "premium_daily": _cap("premium_tier_daily_limit"),
        }
        if read_ok:
            # Only a real read is cached or remembered; the defaults stand in for one interval.
            self.limits_cache.set(key, caps)
            self._caps_last_known = caps
        return caps

    async def get_guild_limits(
        self, guild_id: str, use_cache: bool = True, *,
        settings: Optional[Dict[str, Any]] = None, now: datetime = None,
    ) -> Dict[str, Any]:
        """
        A guild's limits, from its premium state at this moment.

        - ``max_rules``: how many rules may be SWITCHED ON. Paid premium only: the grace
          period after a lapse keeps what is already on running, it never lets more be
          switched on (add_rule / update_rule and the dashboard gate on this).
        - ``run_max_rules``: how many active rules FORWARD right now (the oldest count first,
          ``rules_within_cap``), or None for no run-time cap. Only a server with premium
          history is capped: the premium cap while premium or its grace period lasts, else
          the free cap. A server that never had premium (and an unreadable premium state)
          forwards every rule it has switched on.
        - ``daily_limit``: the forwarding allowance that applies right now (premium while
          premium or its grace period lasts).
        - ``is_premium``: paid premium now. ``premium_active``: premium features run (paid,
          in grace, or premium unreadable). ``in_grace`` / ``premium_expired`` /
          ``premium_ended_at`` / ``grace_ends_at`` describe a lapse.
        - ``free_max_rules`` / ``free_daily_limit`` / ``premium_max_rules``: the plans' caps,
          for notices.

        Nothing here is stored: premium is read at use time, so when premium returns every
        limit is back at once.
        """
        access = await self.get_premium_access(
            guild_id, settings=settings, use_cache=use_cache, now=now
        )
        caps = await self.get_plan_caps(str(guild_id), use_cache=use_cache)
        if not access.capped:
            run_max_rules = None
        elif access.premium or access.in_grace:
            run_max_rules = caps["premium_rules"]
        else:
            run_max_rules = caps["free_rules"]
        return {
            "max_rules": caps["premium_rules"] if access.premium else caps["free_rules"],
            "run_max_rules": run_max_rules,
            "daily_limit": caps["premium_daily"] if access.active else caps["free_daily"],
            "is_premium": access.premium,
            "premium_active": access.active,
            "in_grace": access.in_grace,
            "premium_expired": access.expired,
            "premium_ended_at": access.ended_at if access.lapsed else None,
            "grace_ends_at": access.grace_ends_at if access.lapsed else None,
            "free_max_rules": caps["free_rules"],
            "free_daily_limit": caps["free_daily"],
            "premium_max_rules": caps["premium_rules"],
        }

    def _invalidate_premium(self, guild_id: str) -> None:
        """Drop cached premium + limits state for a guild after subscription change. A
        change notification also means the database answered, so a pending retry wait for
        this guild ends too."""
        self.premium_cache.invalidate(guild_id)
        self.limits_cache.invalidate(guild_id)
        self._premium_retry_at.pop(str(guild_id), None)

    # ==================== Premium lapse (a grace period, nothing switched off) ====================
    #
    # Premium is checked at use time (get_premium_access / get_guild_limits): every premium
    # feature runs while the server has premium or is inside the grace period after a lapse,
    # and simply stops running after it. Nothing stored is switched off or rewritten, so
    # when premium returns everything works again at once.
    #
    # The grace is anchored to when premium actually ended (premium_reading_from: the
    # entitlement's own end, or when it was removed; the stored state's expiry once passed).
    # A lapse writes two things, never touching the server's rules or settings:
    #
    # 1. Its record on the guild_settings doc:
    #        premium_lapse: {first_seen_at, ended_at, history_claim_at, settled_at}
    #    (Unix seconds). ended_at is the EARLIEST end seen for this lapse episode (or
    #    first_seen_at when no end time exists anywhere). It only ever moves earlier, so a
    #    later re-stamp of an entitlement record never moves the end, or the grace, later;
    #    premium_access_from caps the computed end with it. A record from an earlier episode
    #    (premium started again after its end) is replaced. settled_at: the grace is over and
    #    the history entry written; the sweep skips the server until its premium changes.
    # 2. Its change-history entry, exactly once per lapse episode, whatever happens to the
    #    log-channel post: audit_logs {category "premium", action "premium_lapse_grace",
    #    payload {ended_at, grace_ends_at, active_rules, free_cap, free_daily_limit,
    #    notice, notice_attempts}}. It outlives the settings doc, so after kicking and
    #    re-inviting the bot the new record takes its ended_at and nothing restarts. One
    #    writer at a time: history_claim_at on the record (taken over after
    #    PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS if that process died). payload.notice is the
    #    "Premium has ended" post's state (NOTICE_*): owed only inside the grace, claimed
    #    before it is sent so it never goes out twice, retried after a passing failure at
    #    most PREMIUM_LAPSE_NOTICE_ATTEMPTS times, never retried when there is nowhere to
    #    post. A lapse first seen after its grace gets the entry ("not_sent") and the panel
    #    and dashboard notes, never a late post.
    #
    # The record stays while premium is gone and is removed when it returns. Only a server
    # with premium history is ever recorded. Every write is conditional on what it read.

    async def find_premium_lapse_candidates(
        self, now: datetime = None, *, since: datetime = None
    ) -> List[str]:
        """Guild ids that may need a lapse check.

        Always: every server with an UNSETTLED lapse record (in its grace, or not yet
        written to the change history), from the partial index ``premium_lapse_open`` on
        guild_settings (storage/settings/collections.py), which holds only servers that
        ever lapsed. A SETTLED lapse (grace over, history entry written) is not here.

        With ``since`` (the sweep's mark, ``get_premium_sweep_mark``), only what CHANGED
        since then: servers whose premium_state doc the engine rewrote after ``since`` and
        that are not premium now (the engine rewrites it on every grant, removal, use and
        recompute, including the reconcile sweep and the legacy migration), servers whose
        grant ran out (``expires_at``) after ``since``, and, for a state a failed recompute
        left stale, servers with an entitlement record that ran out (``ends_at``) or was
        removed (``last_updated_at``) after ``since``, and servers whose
        settings document was created after ``since`` (re-invited after a kick, which
        deletes the lapse record). Each is a range read on an index declared in
        storage/settings/collections.py (``relay_premium_changed``,
        ``relay_premium_expiry``, ``relay_entitlement_ends``, ``relay_entitlement_changed``,
        ``relay_settings_created``), so a run costs what changed, not how many servers
        exist: a server with nothing to do, never-premium or long lapsed, is not read at all.

        Without ``since`` (the first run, or the mark was lost or unusable) the full scan:
        every server whose stored state is not premium now, and every server with an
        entitlement record that no longer grants, except settled lapses whose state doc and
        records did not change after ``settled_at``. It reads every such document once, so it
        is made only when there is no mark; every later run uses the windows above."""
        now_dt = now or datetime.now(timezone.utc)
        ids: List[str] = []
        seen = set()
        settled: Dict[str, int] = {}

        def _add(gid) -> None:
            if gid and str(gid) not in seen:
                seen.add(str(gid))
                ids.append(str(gid))

        settings = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        lapse_filter: Dict[str, Any] = {"premium_lapse.first_seen_at": {"$exists": True}}
        if since is not None:
            lapse_filter["premium_lapse.settled_at"] = {"$exists": False}
        async for doc in settings.find(
            lapse_filter, projection={"guild_id": 1, "premium_lapse.settled_at": 1},
        ):
            settled_at = (doc.get("premium_lapse") or {}).get("settled_at")
            if settled_at is None:
                _add(doc.get("guild_id"))
            elif doc.get("guild_id"):
                settled[str(doc["guild_id"])] = int(settled_at)
        states = self.db.get_collection("discord_forwarding_bot", "premium_state")
        if since is not None:
            since_dt = ensure_utc(since)
            not_premium_now = [{"is_premium": {"$ne": True}}, {"expires_at": {"$lte": now_dt}}]
            entitlements = self.db.get_collection("discord_forwarding_bot", "entitlements")
            for collection, query, id_field in (
                # The state the engine rewrote and that is not premium now (a premium
                # server's own refreshes, such as every reconcile, are not candidates).
                (states, {"scope": "guild", "updated_at": {"$gt": since_dt},
                          "$or": not_premium_now}, "scope_id"),
                # A time-limited grant that ran out, which rewrites nothing.
                (states, {"scope": "guild", "expires_at": {"$gt": since_dt, "$lte": now_dt}},
                 "scope_id"),
                # The records themselves, for a state left stale by a recompute that failed:
                # one that ran out, and one removed since. (Using one up is never a lapse:
                # a used-up record grants no premium history, see granted_span.)
                (entitlements, {"scope": "guild", "ends_at": {"$gt": since_dt, "$lte": now_dt}},
                 "scope_id"),
                (entitlements, {"scope": "guild", "last_updated_at": {"$gt": since_dt},
                                "deleted": True}, "scope_id"),
                # A server that (re)joined since: kicking the bot deletes the settings
                # document and its lapse record, and setup_new_guild writes a fresh one
                # stamped created_at, so a lapse in progress is recorded again.
                (settings, {"created_at": {"$gt": since_dt}}, "guild_id"),
            ):
                async for doc in collection.find(query, projection={id_field: 1}):
                    _add(doc.get(id_field))
            return ids
        async for doc in states.find(
            {"scope": "guild", "$or": [
                {"is_premium": {"$ne": True}},
                {"expires_at": {"$lte": now_dt}},
            ]},
            projection={"scope_id": 1, "updated_at": 1},
        ):
            gid = str(doc.get("scope_id") or "")
            changed = _ts(doc.get("updated_at"))
            if gid in settled and (changed is None or changed <= settled[gid]):
                continue
            _add(gid)
        # And from the records themselves, every server with one that no longer grants
        # (removed, or past its end; a used-up record is never history), so a lapse that
        # shows only in its records (no state doc, or a stale one, after a failed
        # recompute) is found too. A one-off scan of the guild records that ended, made
        # only by a run with no mark; a settled lapse whose records did not change after
        # settled_at (written, or a later end passed) is skipped like above.
        entitlements = self.db.get_collection("discord_forwarding_bot", "entitlements")
        async for doc in entitlements.find(
            {"scope": "guild", "consumed": {"$ne": True}, "$or": [
                {"deleted": True},
                {"ends_at": {"$lte": now_dt}},
            ]},
            projection={"scope_id": 1, "last_updated_at": 1, "ends_at": 1},
        ):
            gid = str(doc.get("scope_id") or "")
            changed = [t for t in (_ts(doc.get("last_updated_at")), _ts(doc.get("ends_at"))) if t is not None]
            if gid in settled and (not changed or max(changed) <= settled[gid]):
                continue
            _add(gid)
        return ids

    async def get_premium_sweep_mark(
        self, now: datetime = None
    ) -> Tuple[Optional[datetime], List[str]]:
        """The lapse sweep's mark: ``(since, retry)``. ``since`` is where the next run's
        change window starts (None: no mark yet, so a full scan); ``retry`` the servers
        whose check failed last run, checked again whatever changed. Kept in bot_settings
        (_id PREMIUM_SWEEP_MARK_ID): one bot-wide document, not per-server state.

        A mark that cannot be right is not trusted: ``since`` missing, not a time, or later
        than ``now`` (trusting it would skip every change since the last good mark for
        good), or ``retry`` not a list of server ids. It is treated as no mark, so the run
        is the full scan, with one warning."""
        now_dt = ensure_utc(now or datetime.now(timezone.utc))
        doc = await self.db.get_collection("discord_forwarding_bot", "bot_settings").find_one(
            {"_id": PREMIUM_SWEEP_MARK_ID}
        )
        if not doc:
            return None, []
        since, retry = doc.get("since"), doc.get("retry", [])
        problem = None
        if not isinstance(since, datetime):
            problem = "its start is missing or not a time"
        elif ensure_utc(since) > now_dt:
            problem = f"its start {ensure_utc(since).isoformat()} is in the future"
        elif not isinstance(retry, list) or not all(
            isinstance(g, (str, int)) and not isinstance(g, bool) for g in retry
        ):
            problem = "its retry list is not a list of server ids"
        if problem is not None:
            logger.warning(f"Premium lapse sweep mark ignored ({problem}); this run scans every server.")
            return None, []
        return ensure_utc(since), [str(g) for g in retry]

    async def save_premium_sweep_mark(self, since: datetime, retry: List[str]) -> None:
        """Record a finished sweep: the next one looks at changes after ``since`` (the run's
        start, less the overlap) and checks ``retry`` again. Saved only once every candidate
        was checked or listed for retry, so nothing that changed is skipped."""
        await self.db.get_collection("discord_forwarding_bot", "bot_settings").update_one(
            {"_id": PREMIUM_SWEEP_MARK_ID},
            {"$set": {"since": ensure_utc(since), "retry": [str(g) for g in retry],
                      "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    async def check_premium_lapse(
        self, guild_id: str, *, now: datetime = None
    ) -> PremiumLapseOutcome:
        """Record a new lapse, report a recorded one, or remove the record once premium is
        back. Never touches the server's rules or settings. See the block comment above.

        Every read here is uncached (it runs a few times an hour), and a failed read raises
        before anything is written, so an unreadable premium state never records a lapse."""
        gid = str(guild_id)
        now_dt = now or datetime.now(timezone.utc)
        now_ts = int(now_dt.timestamp())
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")

        doc = await collection.find_one({"guild_id": gid}, {"rules": 1, "premium_lapse": 1})
        if doc is None:
            return PremiumLapseOutcome(action=LAPSE_NONE, guild_id=gid)
        lapse = doc.get("premium_lapse") if isinstance(doc.get("premium_lapse"), dict) else None
        # Truthy, the same test the forwarder uses to decide a rule is switched on.
        active = [r for r in (doc.get("rules") or []) if r.get("is_active")]
        outcome = PremiumLapseOutcome(action=LAPSE_NONE, guild_id=gid, active_rules=len(active))

        async def _clear(renewed: bool) -> PremiumLapseOutcome:
            res = await collection.update_one(
                {"guild_id": gid, "premium_lapse.first_seen_at": lapse.get("first_seen_at")},
                {"$unset": {"premium_lapse": ""}},
            )
            if res.modified_count:
                self._settings_store.invalidate(gid)
                outcome.action = LAPSE_CLEARED
                outcome.renewed = renewed
            return outcome

        reading = await self._read_premium_facts(gid, now_dt)
        access = premium_access_from(reading, None, now_ts)
        if access.premium:
            return await _clear(renewed=True) if lapse else outcome
        if not access.history:
            # Never had premium (or its records are gone): nothing to record, and a record
            # with no history behind it is simply removed.
            return await _clear(renewed=False) if lapse else outcome

        # This lapse episode's change-history entry, if one was written (it survives kicking
        # and re-inviting the bot). An entry or a record whose end is before the latest
        # moment premium was granted belongs to an earlier episode and is ignored.
        # One index-served read of at most one small document: the earliest entry of this
        # episode (the partial index premium_lapse_history on audit_logs, declared in
        # storage/settings/collections.py), never the guild's whole change history.
        floor = reading.get("latest_grant")
        audit = self.db.get_collection("discord_forwarding_bot", "audit_logs")
        entries = [
            e async for e in audit.find(
                {
                    "guild_id": gid,
                    "action": "premium_lapse_grace",
                    "payload.ended_at": {"$gte": int(floor) if floor is not None else 0},
                },
                projection={"payload.ended_at": 1, "payload.notice": 1},
            ).sort([("payload.ended_at", pymongo.ASCENDING)]).limit(1)
            if lapse_end_in_episode((e.get("payload") or {}).get("ended_at"), floor)
        ]
        entry = entries[0] if entries else None
        stale = lapse if lapse and not lapse_end_in_episode(lapse.get("ended_at"), floor) else None

        # The earliest end seen for this episode: the computed one, the record's, the
        # entry's. When no end time exists anywhere, now (the first sighting).
        known = [access.ended_at]
        if lapse and stale is None:
            known.append(lapse.get("ended_at"))
        if entry is not None:
            known.append(entry["payload"]["ended_at"])
        known = [int(k) for k in known if k is not None]
        anchor = min(known) if known else now_ts

        if lapse is None or stale is not None:
            res = await collection.update_one(
                {"guild_id": gid, "premium_lapse": {"$exists": False}} if lapse is None else
                {"guild_id": gid, "premium_lapse.first_seen_at": stale.get("first_seen_at")},
                {"$set": {"premium_lapse": {"first_seen_at": now_ts, "ended_at": anchor}}},
            )
            if not res.modified_count:
                # Another process recorded it at this moment; its check handles the rest.
                return outcome
            self._settings_store.invalidate(gid)
            lapse = {"first_seen_at": now_ts, "ended_at": anchor}
            outcome.action = LAPSE_RECORDED
        elif int(lapse["ended_at"]) > anchor:
            # Only ever earlier, never later.
            res = await collection.update_one(
                {"guild_id": gid, "premium_lapse.first_seen_at": lapse.get("first_seen_at")},
                {"$min": {"premium_lapse.ended_at": anchor}},
            )
            if res.modified_count:
                self._settings_store.invalidate(gid)
            lapse = {**lapse, "ended_at": anchor}

        access = premium_access_from(reading, lapse, now_ts)
        outcome.first_seen_at = lapse.get("first_seen_at")
        outcome.ended_at = access.ended_at
        outcome.grace_ends_at = access.grace_ends_at
        if outcome.action != LAPSE_RECORDED:
            outcome.action = LAPSE_IN_GRACE if access.in_grace else LAPSE_EXPIRED

        if entry is None:
            entry = await self._write_lapse_history(gid, lapse, access, len(active))
        elif int(entry["payload"]["ended_at"]) > anchor:
            await audit.update_one(
                {"_id": entry["_id"]},
                {"$min": {"payload.ended_at": anchor,
                          "payload.grace_ends_at": anchor + PREMIUM_LAPSE_GRACE_SECONDS}},
            )
        if entry is not None:
            outcome.history_id = entry["_id"]
            outcome.notice_state = (entry.get("payload") or {}).get("notice")
        # Owed only inside the grace, and only while the entry says so. A lapse first seen
        # after its grace (premium ended long ago) gets no late post.
        outcome.notice_due = access.in_grace and outcome.notice_state == NOTICE_DUE
        if entry is not None and not access.in_grace and lapse.get("settled_at") is None:
            # Settled: the grace is over and the history entry is written, so nothing is
            # left to do until premium changes again. The sweep skips it from now on
            # (find_premium_lapse_candidates); the premium events still check it at once.
            res = await collection.update_one(
                {"guild_id": gid, "premium_lapse.first_seen_at": lapse.get("first_seen_at"),
                 "premium_lapse.settled_at": {"$exists": False}},
                {"$set": {"premium_lapse.settled_at": now_ts}},
            )
            if res.modified_count:
                self._settings_store.invalidate(gid)
        return outcome

    async def _write_lapse_history(
        self, gid: str, lapse: Dict[str, Any], access: PremiumAccess, active_rules: int
    ) -> Optional[Dict[str, Any]]:
        """Write this lapse's change-history entry. One writer at a time: the claim on the
        lapse record (taken over once PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS old, in case the
        process that held it died before writing). Returns the entry, or None when another
        process holds the claim. Raises (and hands the claim back) when the write fails."""
        now_ts = int(datetime.now(timezone.utc).timestamp())
        # Read before the claim, so a failed read never leaves a claim behind.
        caps = await self.get_plan_caps(gid)
        collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")
        claim = await collection.update_one(
            {
                "guild_id": gid,
                "premium_lapse.first_seen_at": lapse.get("first_seen_at"),
                "$or": [
                    {"premium_lapse.history_claim_at": {"$exists": False}},
                    {"premium_lapse.history_claim_at": {
                        "$lte": now_ts - PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS}},
                ],
            },
            {"$set": {"premium_lapse.history_claim_at": now_ts}},
        )
        if not claim.modified_count:
            return None
        # The audit writer's document shape (audit/writer.py), written here directly so a
        # failure raises instead of being swallowed, with the notice state on it.
        entry = {
            "_id": ObjectId(),
            "category": "premium",
            "guild_id": gid,
            "actor_id": "system",
            "action": "premium_lapse_grace",
            "payload": {
                "ended_at": access.ended_at,
                "grace_ends_at": access.grace_ends_at,
                "active_rules": active_rules,
                "free_cap": caps["free_rules"],
                "free_daily_limit": caps["free_daily"],
                "notice": NOTICE_DUE if access.in_grace else NOTICE_NOT_SENT,
                "notice_attempts": 0,
            },
            "created_at": datetime.now(timezone.utc),
        }
        try:
            await self.db.get_collection("discord_forwarding_bot", "audit_logs").insert_one(entry)
        except Exception:
            await collection.update_one(
                {"guild_id": gid, "premium_lapse.history_claim_at": now_ts},
                {"$unset": {"premium_lapse.history_claim_at": ""}},
            )
            raise
        return entry

    async def claim_premium_lapse_notice(
        self, guild_id: str, history_id: Any, *, now: datetime = None
    ) -> bool:
        """Claim the "Premium has ended" notice of the lapse whose change-history entry is
        ``history_id``. True for exactly one caller (the one that posts it). One conditional
        write on the entry, which outlives the settings doc, so two sweeps, two processes, a
        restart or a kick and re-invite never send it twice. A process that dies holding the
        claim leaves the notice unsent rather than risk sending it twice."""
        now_ts = int((now or datetime.now(timezone.utc)).timestamp())
        res = await self.db.get_collection("discord_forwarding_bot", "audit_logs").update_one(
            {"_id": history_id, "guild_id": str(guild_id), "payload.notice": NOTICE_DUE},
            {"$set": {"payload.notice": NOTICE_SENDING, "payload.notice_claimed_at": now_ts}},
        )
        return bool(res.modified_count)

    async def finish_premium_lapse_notice(
        self, guild_id: str, history_id: Any, result: str
    ) -> Optional[str]:
        """Settle a claimed notice: ``NOTICE_POSTED``, ``NOTICE_NOWHERE`` (no log channel, or
        one the bot cannot post in: never retried), or ``NOTICE_RETRY`` (a passing failure:
        owed again on the next sweep, until PREMIUM_LAPSE_NOTICE_ATTEMPTS failures, then
        ``NOTICE_GAVE_UP``). Returns the state written, None when this caller held no claim."""
        audit = self.db.get_collection("discord_forwarding_bot", "audit_logs")
        claimed = {"_id": history_id, "guild_id": str(guild_id), "payload.notice": NOTICE_SENDING}
        entry = await audit.find_one(claimed, {"payload": 1})
        if entry is None:
            return None
        if result == NOTICE_RETRY:
            attempts = int((entry.get("payload") or {}).get("notice_attempts") or 0) + 1
            state = NOTICE_GAVE_UP if attempts >= PREMIUM_LAPSE_NOTICE_ATTEMPTS else NOTICE_DUE
            update = {"$set": {"payload.notice": state, "payload.notice_attempts": attempts}}
        else:
            state = result
            update = {"$set": {"payload.notice": state}}
        res = await audit.update_one(claimed, update)
        return state if res.modified_count else None

    def get_metrics(self) -> Dict[str, Any]:
        """Get guild management metrics."""
        return self.metrics.copy()

    # ==================== Runtime state (ephemeral, TTL'd) ====================

    async def get_runtime_state(self, guild_id: str, key: str) -> Optional[datetime]:
        """Return the `updated_at` timestamp for a (guild_id, key) entry, or None."""
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "runtime_state")
            doc = await collection.find_one({"guild_id": guild_id, "key": key})
            if not doc:
                return None
            ts = doc.get("updated_at")
            if ts and ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return ts
        except Exception as e:
            logger.warning(f"get_runtime_state failed ({guild_id}/{key}): {describe_error(e)}")
            return None

    async def touch_runtime_state(self, guild_id: str, key: str) -> None:
        """Upsert a (guild_id, key) entry with updated_at=now, under the same
        ``"{guild_id}:{key}"`` _id claim_runtime_state uses, so the two never create
        competing entries for one key."""
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "runtime_state")
            await collection.update_one(
                {"_id": f"{guild_id}:{key}"},
                {"$set": {
                    "guild_id": guild_id,
                    "key": key,
                    "updated_at": datetime.now(timezone.utc),
                }},
                upsert=True
            )
        except Exception as e:
            logger.warning(f"touch_runtime_state failed ({guild_id}/{key}): {describe_error(e)}")

    async def claim_runtime_state(
        self, guild_id: str, key: str, cooldown: timedelta, *, now: datetime = None
    ) -> bool:
        """Claim a (guild_id, key) cooldown: True for exactly one caller once ``cooldown``
        has passed since the last claim, False for everyone else.

        One conditional upsert, so the read and the stamp cannot be split by another
        message. The entry's ``_id`` is ``"{guild_id}:{key}"``, and the filter only matches
        it when it was stamped at or before ``now - cooldown``:
        - an old entry is matched and re-stamped: this caller wins;
        - no entry yet: the upsert inserts one: this caller wins;
        - a recent entry: nothing matches, the upsert tries to insert a second document
          with the same ``_id`` and MongoDB refuses it with a duplicate key error: someone
          else holds the cooldown, so this caller loses.
        ``_id`` is unique on every collection, so this does not depend on the
        ``(guild_id, key)`` index being present. (While that index exists, an older entry
        written under a random ``_id`` also makes the insert collide, so until it expires
        through the 24h TTL that key stays claimed: fewer notices, never more.)
        Any other failure also answers False, so an unreachable database never makes
        every message post the same notice.
        """
        now = now or datetime.now(timezone.utc)
        try:
            collection = self.db.get_collection("discord_forwarding_bot", "runtime_state")
            await collection.update_one(
                {"_id": f"{guild_id}:{key}", "updated_at": {"$lte": now - cooldown}},
                {"$set": {"guild_id": guild_id, "key": key, "updated_at": now}},
                upsert=True,
            )
            return True
        except DuplicateKeyError:
            return False
        except Exception as e:
            logger.warning(f"claim_runtime_state failed ({guild_id}/{key}): {describe_error(e)}")
            return False

    async def add_rule(self, guild_id, rule_name: str, source_channel_id: int,
                                  destination_channel_id: int, enabled: bool = True,
                                  settings: dict = None,
                                  destination_guild_id: Optional[int] = None) -> Tuple[bool, str]:
        """
        Atomically add a forwarding rule, enforcing the per-guild active-rule
        cap from get_guild_limits.

        ``destination_guild_id`` defaults to ``guild_id`` (same-guild rules)
        when omitted. Wizard cross-guild flows pass the chosen target guild
        through explicitly.

        Returns (success, reason). Reasons: "ok", "limit_reached", "error".
        """
        gid = str(guild_id)
        try:
            limits = await self.get_guild_limits(gid)
            max_rules = int(limits.get("max_rules", 3))

            logger.info(f"Adding forwarding rule '{rule_name}' for guild {gid} (cap={max_rules})")
            resolved_dest_guild = (
                int(destination_guild_id) if destination_guild_id is not None else int(guild_id)
            )
            rule_data = {
                "rule_id": str(uuid.uuid4()),
                "rule_name": rule_name,
                "source_channel_id": source_channel_id,
                "destination_channel_id": destination_channel_id,
                "destination_guild_id": resolved_dest_guild,
                "is_active": enabled,
                "settings": settings or {},
                "schema_version": CURRENT_RULE_SCHEMA_VERSION,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc)
            }

            collection = self.db.get_collection("discord_forwarding_bot", "guild_settings")

            # Atomic guard: only push if active rule count < cap.
            # $expr with $size lets us count active rules in the same op.
            active_filter = {
                "$expr": {
                    "$lt": [
                        {"$size": {
                            "$filter": {
                                "input": {"$ifNull": ["$rules", []]},
                                "as": "r",
                                "cond": {"$eq": ["$$r.is_active", True]}
                            }
                        }},
                        max_rules
                    ]
                }
            }

            result = await collection.update_one(
                {"guild_id": gid, **active_filter},
                {"$push": {"rules": rule_data},
                 "$set": {"updated_at": datetime.now(timezone.utc)}}
            )

            if result.modified_count > 0:
                self._settings_store.invalidate(gid)
                logger.info(f"✅ Added rule '{rule_name}' for guild {gid}")
                return True, "ok"

            # Either the doc doesn't exist, or the cap was reached. Disambiguate.
            existing = await collection.find_one({"guild_id": gid}, {"rules": 1})
            if existing is None:
                # First-time guild - create defaults and retry once (still atomic on retry).
                logger.warning(f"Guild {gid} not found. Creating defaults and retrying rule addition.")
                await self.get_guild_settings(gid)
                retry = await collection.update_one(
                    {"guild_id": gid, **active_filter},
                    {"$push": {"rules": rule_data},
                     "$set": {"updated_at": datetime.now(timezone.utc)}}
                )
                if retry.modified_count > 0:
                    self._settings_store.invalidate(gid)
                    return True, "ok"
                # Still failed - must be cap.
                return False, "limit_reached"

            active_count = sum(1 for r in existing.get("rules", []) if r.get("is_active"))
            if active_count >= max_rules:
                logger.info(f"Rule cap reached for guild {gid} ({active_count}/{max_rules})")
                return False, "limit_reached"

            logger.error(f"add_rule update reported no modification for guild {gid} despite cap not reached")
            return False, "error"
        except Exception as e:
            logger.error(f"❌ Error adding forwarding rule: {describe_error(e)}", exc_info=traceback_for(e))
            return False, "error"

    # ==================== Cross-guild inbound allowlist ====================

    async def get_inbound_allowed(self, dest_guild_id: str) -> List[int]:
        """Return the list of source guild IDs (int) opted in to forward INTO ``dest_guild_id``."""
        settings = await self.get_guild_settings(str(dest_guild_id))
        out: List[int] = []
        for x in settings.get("inbound_allowed_guilds", []) or []:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out

    async def is_inbound_allowed(self, dest_guild_id: str, source_guild_id) -> bool:
        """True iff ``source_guild_id`` is in ``dest_guild_id``'s inbound allowlist."""
        try:
            src = int(source_guild_id)
        except (TypeError, ValueError):
            return False
        return src in set(await self.get_inbound_allowed(dest_guild_id))

    async def set_inbound_allowed(self, dest_guild_id: str, guild_ids: List[int]) -> bool:
        """Replace the inbound allowlist for ``dest_guild_id`` with ``guild_ids``."""
        cleaned: List[int] = []
        for x in guild_ids or []:
            try:
                cleaned.append(int(x))
            except (TypeError, ValueError):
                continue
        # Dedupe while preserving order.
        seen = set()
        unique = []
        for g in cleaned:
            if g in seen:
                continue
            seen.add(g)
            unique.append(g)
        return await self.update_guild_settings(
            str(dest_guild_id), {"inbound_allowed_guilds": unique}
        )
