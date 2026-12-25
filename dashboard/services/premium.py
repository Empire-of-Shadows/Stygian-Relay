"""Premium status helpers for the Relay dashboard (entitlement-backed, read-only).

Reads the derived ``premium_state`` doc that the bot's PremiumManager maintains from
entitlements. The dashboard never writes premium - grants happen in Discord (real entitlements)
or via the bot's owner `/premium-admin grant` command.
"""

from __future__ import annotations

from datetime import datetime, timezone

from dashboard import db


def _ensure_utc(dt):
    if isinstance(dt, datetime) and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def get_premium_status(guild_id: str) -> dict:
    """The plan to show for a guild (``premium_plan``), from its ``premium_state`` doc and
    its entitlement records: the same reading ``get_guild_limits`` decides from, so the
    plan label never disagrees with the limits. A grant whose expiry passed since the bot
    last recomputed reads as not premium; a live record whose state was not recomputed
    reads as premium."""
    gid = str(guild_id)
    doc = await db.premium_state().find_one({"_id": f"guild:{gid}"})
    records = [r async for r in db.entitlements().find({"scope": "guild", "scope_id": gid})]
    return premium_plan(doc, records, datetime.now(timezone.utc))


async def is_guild_premium(guild_id: str) -> bool:
    """True if the guild has active premium."""
    return (await get_premium_status(str(guild_id)))["is_premium"]


#: The defaults the bot writes into ``bot_settings.global_config`` and falls back to when a
#: key is missing (storage_engine/bot_specific/relay/guild/constants.py::DEFAULT_BOT_SETTINGS).
#: They MUST match it, or the dashboard would promise a cap the bot does not enforce.
DEFAULT_LIMITS = {
    "max_rules_per_guild": 15,
    "free_tier_daily_limit": 500,
    "max_rules_premium": 40,
    "premium_tier_daily_limit": 5000,
}


def _limits_for(settings_doc: dict, premium: bool) -> dict:
    rules_key = "max_rules_premium" if premium else "max_rules_per_guild"
    daily_key = "premium_tier_daily_limit" if premium else "free_tier_daily_limit"
    return {
        "max_rules": int(settings_doc.get(rules_key, DEFAULT_LIMITS[rules_key])),
        "daily_limit": int(settings_doc.get(daily_key, DEFAULT_LIMITS[daily_key])),
    }


async def plan_limits() -> dict:
    """Both plans' limits as the bot enforces them right now, for the side-by-side tables."""
    settings_doc = await db.bot_settings().find_one({"_id": "global_config"}) or {}
    return {"free": _limits_for(settings_doc, False), "premium": _limits_for(settings_doc, True)}


#: Days premium features keep working after premium ends. MUST match the bot's
#: PREMIUM_LAPSE_GRACE_DAYS (storage_engine/bot_specific/relay/guild/constants.py).
PREMIUM_LAPSE_GRACE_DAYS = 3
_GRACE_SECONDS = PREMIUM_LAPSE_GRACE_DAYS * 24 * 3600


def _ts(value) -> int | None:
    value = _ensure_utc(value) if isinstance(value, datetime) else None
    return int(value.timestamp()) if value is not None else None


def _granted_span(record: dict, now_ts: int) -> tuple[int | None, int | None] | None:
    """The time an entitlement record ACTUALLY granted premium, ``(start, end)`` in Unix
    seconds, or None when it never did (yet); exactly the bot's ``granted_span``
    (guild_manager.py), which judges it by the engine's own rule (premium/state.py: a
    record grants while not deleted, not used up, started and not ended). The start is
    ``starts_at`` but never before ``first_seen_at`` (a record with no ``starts_at`` started
    when first stored; with neither, the start is unknown and opens no new episode). The end
    is the earliest of its passed ``ends_at`` and its removal (``deleted_at``, else
    ``swept_at`` / ``last_updated_at``). It never granted when not started, or when it ended
    at or before its start; and a used-up (consumed) record never did, whenever it was used
    up (a consumable creates no premium history, a grace or a notice)."""
    if record.get("consumed"):
        return None
    known_starts = [t for t in (_ts(record.get("starts_at")), _ts(record.get("first_seen_at"))) if t is not None]
    start = max(known_starts) if known_starts else None
    if start is not None and start > now_ts:
        return None
    ends: list[int] = []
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


def _granted_until(record: dict, now_ts: int) -> int | None:
    """The latest moment this record PROVES premium was granted, exactly the bot's
    ``granted_until``: its end when firm (its ``ends_at``, or the set-once ``deleted_at``),
    else its start; None when it never granted or its start is unknown. Premium granted
    after a recorded end (a new record, or the same record renewed) starts a new episode;
    a re-stamp of a record that already ended does not."""
    span = _granted_span(record, now_ts)
    if span is None:
        return None
    start, end = span
    unknown_removal = bool(record.get("deleted")) and _ts(record.get("deleted_at")) is None
    if end is not None and not unknown_removal and start is not None:
        return end
    return start


def premium_access(
    state_doc: dict | None, records: list[dict], lapse: dict | None, now: datetime
) -> dict:
    """Whether premium features run right now, decided exactly as the bot decides it
    (guild_manager.premium_reading_from + premium_access_from; a test pins both sides to
    the same answers).

    - Paid premium: the stored state says premium and its expiry has not passed, or an
      entitlement record grants it by itself (not deleted, not used up, started, not ended),
      so a stale ``premium_state`` never caps a paying server.
    - History: an entitlement record that ACTUALLY granted premium for some time
      (``_granted_span``), or a stored state that says premium. A state that says NOT
      premium is not evidence.
    - Premium ended at the latest known end of the records that granted it (``_granted_span``)
      or the stored state's expiry once passed. The bot's lapse record (``ended_at``,
      the earliest end seen for this episode) caps it, so a later re-stamp never moves the
      end later, and stands in when no end time exists anywhere. A lapse record whose end is
      before the latest moment premium was granted (``_granted_until``) belongs to an
      earlier episode and is ignored.
    - Grace: premium features run until ``ended_at`` + the grace period (that instant is
      already after it). A server that never had premium has no run-time cap.
    """
    now = _ensure_utc(now)
    now_ts = int(now.timestamp())
    state = state_doc or {}
    flagged = bool(state.get("is_premium"))
    expires_at = _ts(state.get("expires_at"))
    spans = [s for s in (_granted_span(r, now_ts) for r in records or []) if s is not None]
    ends = [end for _, end in spans if end is not None]
    live = False
    live_ends: list[int | None] = []
    live_tiers: list[str] = []
    for record in records or []:
        # The engine's own test (premium/state.py entitlement_is_active).
        starts = _ts(record.get("starts_at"))
        record_end = _ts(record.get("ends_at"))
        if (not record.get("deleted") and not record.get("consumed")
                and (starts is None or starts <= now_ts) and (record_end is None or record_end > now_ts)):
            live = True
            live_ends.append(record_end)
            if _shown_tier(record.get("tier")) and record["tier"] not in live_tiers:
                live_tiers.append(record["tier"])
    live_until = None if (not live or None in live_ends) else max(live_ends)
    grants = [t for t in (_granted_until(r, now_ts) for r in records or []) if t is not None]
    latest_grant = max(grants) if grants else None

    paid = (flagged and (expires_at is None or now_ts < expires_at)) or (
        live and (live_until is None or now_ts < live_until)
    )
    history = paid or flagged or bool(spans)
    ended_at = None
    if not paid:
        known = [
            e for e in ((max(ends) if ends else None), expires_at if flagged else None,
                        live_until if live else None)
            if e is not None
        ]
        ended_at = max(known) if known else None
        recorded = lapse.get("ended_at") if isinstance(lapse, dict) else None
        if recorded is not None and (latest_grant is None or int(recorded) >= latest_grant):
            ended_at = int(recorded) if ended_at is None else min(ended_at, int(recorded))
    lapsed = not paid and history
    grace_ends_at = ended_at + _GRACE_SECONDS if ended_at is not None else None
    in_grace = lapsed and (grace_ends_at is None or now_ts < grace_ends_at)
    return {
        "premium": paid,
        "history": history,
        "lapsed": lapsed,
        "in_grace": in_grace,
        "expired": lapsed and not in_grace,
        "active": paid or in_grace,
        "capped": paid or history,
        "ended_at": ended_at if lapsed else None,
        "grace_ends_at": grace_ends_at if lapsed else None,
        # For showing the plan (premium_plan): what the live records say on their own.
        "live_until": live_until,
        "live_tiers": live_tiers,
    }


#: The plain label for a premium server whose tier is not known. Never "free".
#: MUST match the bot's PREMIUM_TIER_LABEL (guild_manager.py).
PREMIUM_TIER_LABEL = "premium"


def _shown_tier(tier) -> bool:
    """A tier name worth showing: set, and neither the free nor the unknown placeholder."""
    return isinstance(tier, str) and bool(tier) and tier not in ("free", "unknown")


def premium_plan(state_doc: dict | None, records: list[dict], now: datetime) -> dict:
    """The plan to SHOW, decided exactly as the bot's ``premium_plan_from`` (a test pins
    both): ``is_premium`` is ``premium_access(...)["premium"]``, so the label always matches
    the limits. Premium by the stored state shows the state's tiers and expiry; premium by a
    live entitlement record alone (the state not recomputed) shows that record's tier, else
    the plain ``PREMIUM_TIER_LABEL``, and its end. Never "free" while premium."""
    now = _ensure_utc(now)
    now_ts = int(now.timestamp())
    access = premium_access(state_doc, records, None, now)
    if not access["premium"]:
        return {"is_premium": False, "tier": "free", "tiers": [], "expires_at": None}
    state = state_doc or {}
    expires_at = _ts(state.get("expires_at"))
    state_tiers = [t for t in (state.get("tiers") or [state.get("tier")]) if _shown_tier(t)]
    if state.get("is_premium") and (expires_at is None or now_ts < expires_at):
        tiers = state_tiers or list(access["live_tiers"])
    else:
        tiers = list(access["live_tiers"])
        expires_at = access["live_until"]
    tiers = tiers or [PREMIUM_TIER_LABEL]
    return {
        "is_premium": True,
        "tier": tiers[0],
        "tiers": tiers,
        "expires_at": datetime.fromtimestamp(expires_at, timezone.utc) if expires_at is not None else None,
    }


async def get_premium_access(guild_id: str) -> dict:
    """``premium_access`` for one guild, from its premium_state doc, its entitlement records
    and the bot's lapse record."""
    gid = str(guild_id)
    state_doc = await db.premium_state().find_one({"_id": f"guild:{gid}"})
    records = [r async for r in db.entitlements().find({"scope": "guild", "scope_id": gid})]
    settings = await db.guild_settings().find_one({"guild_id": gid}, {"premium_lapse": 1})
    return premium_access(
        state_doc, records, (settings or {}).get("premium_lapse"), datetime.now(timezone.utc)
    )


async def get_guild_limits(guild_id: str) -> dict:
    """The guild's limits as the bot applies them right now (GuildManager.get_guild_limits).

    ``max_rules`` is how many rules may be switched ON: paid premium only, so the grace
    period never lets more be switched on (create and resume gate on it; editing a rule
    that is already on never does). ``run_max_rules`` is how many active rules forward
    right now (None: no run-time cap, a server that never had premium) and ``daily_limit``
    the allowance that applies: premium's while premium or its grace period lasts.
    """
    settings_doc = await db.bot_settings().find_one({"_id": "global_config"}) or {}
    access = await get_premium_access(str(guild_id))
    free, premium = _limits_for(settings_doc, False), _limits_for(settings_doc, True)
    if not access["capped"]:
        run_max_rules = None
    elif access["premium"] or access["in_grace"]:
        run_max_rules = premium["max_rules"]
    else:
        run_max_rules = free["max_rules"]
    return {
        "max_rules": (premium if access["premium"] else free)["max_rules"],
        "run_max_rules": run_max_rules,
        "daily_limit": (premium if access["active"] else free)["daily_limit"],
        "is_premium": access["premium"],
        "premium_active": access["active"],
        "in_grace": access["in_grace"],
        "premium_expired": access["expired"],
        "premium_ended_at": access["ended_at"],
        "grace_ends_at": access["grace_ends_at"],
        "free_max_rules": free["max_rules"],
        "free_daily_limit": free["daily_limit"],
        "premium_max_rules": premium["max_rules"],
    }


def _oldest_first(rules: list[dict]) -> list[dict]:
    """The bot's rule order for the active-rule cap (guild_manager._rules_oldest_first):
    by ``created_at``, a rule without a stored date counting as the oldest, ties by stored
    order."""
    floor = datetime.min.replace(tzinfo=timezone.utc)

    def key(item):
        index, rule = item
        created = rule.get("created_at")
        created = _ensure_utc(created) if isinstance(created, datetime) else None
        return (created is not None, created or floor, index)

    return [rule for _, rule in sorted(enumerate(rules), key=key)]


def premium_rule_notices(rules: list[dict], limits: dict) -> tuple[str | None, dict[str, str]]:
    """The notice for rules switched on beyond the cap premium allows right now.

    ``rules`` are the stored rules (``created_at`` still a datetime). Returns the page notice
    (None when there is nothing to say) and a notice per rule id. A rule is never switched
    off for premium: it shows as on, and this says it is not forwarding (or, in the grace
    period, the date it stops). Mirrors the panel's ``premium_cap_notes`` rule for rule:

    - rules beyond the cap that applies right now (``run_max_rules``) are not forwarding:
      over the premium limit while premium or its grace lasts, "premium expired" after it;
    - in the grace period, rules that still forward but are beyond the FREE cap stop on the
      date the grace ends;
    - a server with no run-time cap (it never had premium) gets no notice.
    """
    run_cap = limits["run_max_rules"]
    if run_cap is None:
        return None, {}
    run_cap = int(run_cap)
    free_cap = int(limits["free_max_rules"])
    active = [r for r in _oldest_first(rules or []) if r.get("is_active")]
    not_running = active[run_cap:]
    stopping = active[free_cap:run_cap] if limits.get("in_grace") else []
    if not not_running and not stopping:
        return None, {}

    def _count(items: list) -> str:
        return f"{len(items)} active rule" + ("" if len(items) == 1 else "s")

    notices: dict[str, str] = {}
    sentences: list[str] = []
    if stopping:
        ends = limits.get("grace_ends_at")
        when = (
            datetime.fromtimestamp(int(ends), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if ends else None
        )
        sentences.append(
            f"{_count(stopping)} beyond the free limit of {free_cap} keep forwarding "
            + (f"until {when}" if when else f"for {PREMIUM_LAPSE_GRACE_DAYS} days after premium ended")
            + ", then stop until premium is renewed."
        )
        per_rule = (
            f"Premium has ended: this rule stops forwarding on {when} unless premium is renewed."
            if when else
            "Premium has ended: this rule stops forwarding when the grace period ends unless "
            "premium is renewed."
        )
        notices.update({str(r.get("rule_id")): per_rule for r in stopping})
    if not_running:
        if limits.get("premium_expired"):
            sentences.append(
                f"{_count(not_running)} beyond the free limit of {run_cap} are switched on but "
                "not forwarding."
            )
            per_rule = (
                "Premium has expired: this rule is switched on but not forwarding, because it is "
                f"beyond the free limit of {run_cap} active rules."
            )
        else:
            sentences.append(
                f"{_count(not_running)} beyond the premium limit of {run_cap} are switched on "
                "but not forwarding."
            )
            per_rule = (
                "This rule is switched on but not forwarding, because it is beyond the premium "
                f"limit of {run_cap} active rules."
            )
        notices.update({str(r.get("rule_id")): per_rule for r in not_running})

    if limits.get("in_grace"):
        head = "Premium has ended."
    elif limits.get("premium_expired"):
        head = "Premium has expired."
    else:
        head = "Over the premium limit."
    tail = "Nothing is deleted or changed."
    if not_running:
        tail += (
            " Pause or delete enough rules"
            + (", or renew premium," if limits.get("premium_expired") else "")
            + " and they forward again."
        )
    return " ".join([head, *sentences, tail]), notices
