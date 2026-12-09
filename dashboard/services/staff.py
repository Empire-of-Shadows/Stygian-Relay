"""The figures behind the staff dashboard (owner ruling 2026-12-06).

Fleet staff hold named permissions in the shared registry ``WebSessions.Staff`` (read
through the vendored ``_engine/auth/staff.py``). Stygian-Relay's permission:

- ``relay.stats`` - server-level figures across every server: the server list with names
  and member counts, and how often each slash command and each button is used, per server
  and overall. NEVER anything about an individual member: the two collections read here
  hold no member data, and every row below is built from a fixed set of keys, so a field
  that one day appears on a stored document can never reach a response by accident.

Both collections are written by the bot, not here, and either may be empty (the bot fills
them after deploy) or partly filled. Every figure degrades to ``None`` ("not known yet"),
never to a made-up zero:

- ``usage_daily`` (``discord_forwarding_bot.UsageDaily``): one document per server per UTC
  day, ``guild_id`` STRING, ``date`` "YYYY-MM-DD", ``total``, ``commands`` {name: count},
  ``components`` {name: count}, ``features`` {name: count}, ``event_total``. The headline
  is ``total + event_total`` (interactions and events, each counted once).
- ``guild_directory`` (``discord_forwarding_bot.GuildDirectory``): one document per server
  the bot is or was in, ``guild_id`` STRING, ``name``, ``icon`` (hash), ``member_count``,
  ``present``, ``first_seen_at``.

Reads are bounded: a projection, the date window, and a hard cap on documents (a warning
is logged when it is reached, and the figures then cover the newest documents only). Each
read is cached in-process for ``CACHE_SECONDS``, keyed by its arguments.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from dashboard import db
from storage.log import get_logger
from storage.usage import split_feature_key

logger = get_logger("dashboard.services.staff")

#: Every staff permission Stygian-Relay knows starts with this.
STAFF_PERMISSION_PREFIX = "relay."
#: The permission that opens the server list and the usage figures.
STATS_PERMISSION = "relay.stats"

#: The usage windows a staff member may ask for, in days.
USAGE_WINDOWS = (7, 30, 90)
#: The window the server list and the headline use.
SERVER_USAGE_DAYS = 30
#: How many servers ``top_servers`` names.
TOP_SERVERS = 10

#: The most documents one read takes. One usage document is one server-day, so a 90 day
#: window covers about 550 servers before this is reached.
USAGE_DOC_CAP = 50_000
DIRECTORY_DOC_CAP = 20_000

#: How long one read is reused, in seconds.
CACHE_SECONDS = 60.0
_CACHE_MAX_ENTRIES = 256

_USAGE_PROJECTION = {
    "_id": 0, "guild_id": 1, "date": 1,
    "total": 1, "event_total": 1,
    "commands": 1, "components": 1, "features": 1,
}
_DIRECTORY_PROJECTION = {"_id": 0, "guild_id": 1, "name": 1, "icon": 1, "member_count": 1,
                         "present": 1, "first_seen_at": 1}

#: A Discord icon hash ("a_" marks an animated one). Anything else is not turned into a URL.
_ICON_HASH = re.compile(r"^(a_)?[0-9a-fA-F]{6,64}$")
_DATE_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FEATURE_KEY_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_MAX_NAME_CHARS = 100
_MAX_FEATURE_NAME_CHARS = 100


class StatsUnavailable(Exception):
    """A read the stats depend on failed. The router answers 503 with a plain sentence."""


# ── Collection reader (works on both PyMongo AsyncCollection and CollectionManager) ──


async def _find_many(
    collection: Any,
    query: dict[str, Any],
    *,
    projection: dict[str, int],
    sort: list[tuple[str, int]] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    # Check the class (not the instance): PyMongo's AsyncCollection.__getattr__ treats any
    # unknown attribute as a sub-collection and returns a non-callable AsyncCollection, so
    # hasattr(collection, "find_many") is True on a real PyMongo collection and raises TypeError.
    if getattr(type(collection), "find_many", None) is not None:
        kwargs: dict[str, Any] = {"projection": projection}
        if sort is not None:
            kwargs["sort"] = sort
        if limit is not None:
            kwargs["limit"] = limit
        return await collection.find_many(query, **kwargs)
    cursor = collection.find(query, projection)
    if sort is not None:
        cursor = cursor.sort(sort)
    if limit is not None:
        cursor = cursor.limit(limit)
    return await cursor.to_list(length=limit)


# ── The in-process cache ─────────────────────────────────────────────────────

_cache: dict[tuple, tuple[float, Any]] = {}


def clear_cache() -> None:
    """Forget every cached read (the tests call this between cases)."""
    _cache.clear()


async def _cached(key: tuple, load: Callable[[], Awaitable[Any]]) -> Any:
    """``load()``'s answer, reused for ``CACHE_SECONDS``. A failure is never cached."""
    now = time.monotonic()
    hit = _cache.get(key)
    if hit is not None and hit[0] > now:
        return hit[1]
    value = await load()
    if len(_cache) >= _CACHE_MAX_ENTRIES:
        for stale in [k for k, (expires, _) in _cache.items() if expires <= now]:
            del _cache[stale]
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            _cache.clear()
    _cache[key] = (now + CACHE_SECONDS, value)
    return value


# ── Small, strict readers for stored values ──────────────────────────────────


def _guild_id(value: Any) -> str | None:
    """A stored guild id as a string of digits, or None when it is not one."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    return text if text.isascii() and text.isdigit() and len(text) <= 25 else None


def _count(value: Any) -> int | None:
    """A stored count as a non-negative int, or None when it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _counts(value: Any) -> dict[str, int]:
    """A stored ``{feature name: count}`` map, keeping only well-formed positive entries."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for name, raw in value.items():
        count = _count(raw)
        if isinstance(name, str) and name and len(name) <= _MAX_FEATURE_NAME_CHARS and count:
            out[name] = count
    return out


def _iso(value: Any) -> str | None:
    """A stored timestamp (datetime, or Unix seconds) as ISO-8601 UTC; else None."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:_MAX_NAME_CHARS] if text else None


def icon_url(guild_id: str, icon: Any) -> str | None:
    """The server's icon on Discord's CDN, or None when no well-formed hash is stored."""
    if not isinstance(icon, str) or not _ICON_HASH.match(icon):
        return None
    return f"https://cdn.discordapp.com/icons/{guild_id}/{icon}.png?size=64"


def _today() -> date:
    """Today's UTC date: the bot keys usage by UTC day."""
    return datetime.now(timezone.utc).date()


def window_dates(days: int, today: date | None = None) -> list[str]:
    """The ``days`` UTC dates ending today, oldest first, as "YYYY-MM-DD"."""
    today = today or _today()
    return [(today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]


# ── The server directory ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class DirectoryEntry:
    guild_id: str
    name: str | None
    icon_url: str | None
    member_count: int | None
    present: bool
    first_seen_at: str | None


async def _load_directory() -> list[DirectoryEntry]:
    try:
        docs = await _find_many(
            db.guild_directory(),
            {},
            projection=_DIRECTORY_PROJECTION,
            limit=DIRECTORY_DOC_CAP + 1,
        )
    except Exception as exc:
        # Never the exception text: it can carry a connection string.
        logger.warning("Guild directory read failed (%s)", type(exc).__name__)
        raise StatsUnavailable from None
    if len(docs) > DIRECTORY_DOC_CAP:
        logger.warning(
            "Guild directory has more than %d documents; reading the first %d only",
            DIRECTORY_DOC_CAP,
            DIRECTORY_DOC_CAP,
        )
        docs = docs[:DIRECTORY_DOC_CAP]
    entries: dict[str, DirectoryEntry] = {}
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        gid = _guild_id(doc.get("guild_id"))
        if gid is None:
            continue
        entries[gid] = DirectoryEntry(
            guild_id=gid,
            name=_name(doc.get("name")),
            icon_url=icon_url(gid, doc.get("icon")),
            member_count=_count(doc.get("member_count")),
            present=doc.get("present") is True,
            first_seen_at=_iso(doc.get("first_seen_at")),
        )
    return list(entries.values())


async def directory() -> list[DirectoryEntry]:
    """Every server the bot is or was in, as the bot last recorded it. Cached."""
    return await _cached(("directory",), _load_directory)


# ── Usage ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FeatureAggregate:
    total: int
    servers: int
    metrics: dict[str, tuple[int, int]]


@dataclass(frozen=True)
class UsageWindow:
    """Usage summed over one window (and optionally one server and/or one feature)."""
    days: int
    dates: tuple[str, ...]
    #: False when the bot has recorded no usage at all yet: every figure is "not known yet".
    recorded: bool
    total: int
    daily: dict[str, int]
    by_guild: dict[str, int]
    guild_features: dict[str, dict[str, int]]
    features: dict[str, FeatureAggregate]
    commands: dict[str, tuple[int, int]]     # name -> (count, servers that used it)
    components: dict[str, tuple[int, int]]


def _features(totals: dict[str, int], servers: dict[str, set[str]]) -> dict[str, tuple[int, int]]:
    return {name: (count, len(servers.get(name, ()))) for name, count in totals.items()}


async def _load_usage(
    days: int,
    guild_id: str | None,
    feature: str | None,
    dates: tuple[str, ...],
) -> UsageWindow:
    collection = db.usage_daily()
    query: dict[str, Any] = {"date": {"$in": list(dates)}}
    if guild_id is not None:
        query["guild_id"] = guild_id
    try:
        docs = await _find_many(
            collection,
            query,
            projection=_USAGE_PROJECTION,
            sort=[("date", -1)],
            limit=USAGE_DOC_CAP + 1,
        )
        recorded = bool(docs) or await collection.find_one(
            {}, projection={"_id": 0, "date": 1}
        ) is not None
    except Exception as exc:
        logger.warning("Usage read failed (%s)", type(exc).__name__)
        raise StatsUnavailable from None
    if len(docs) > USAGE_DOC_CAP:
        logger.warning(
            "Usage window of %d days has more than %d documents; the figures cover "
            "the newest %d only",
            days,
            USAGE_DOC_CAP,
            USAGE_DOC_CAP,
        )
        docs = docs[:USAGE_DOC_CAP]

    in_window = set(dates)
    daily = {d: 0 for d in dates}
    by_guild: dict[str, int] = {}
    guild_features: dict[str, dict[str, int]] = {}
    feature_totals: dict[str, int] = {}
    feature_servers: dict[str, set[str]] = {}
    feature_metric_totals: dict[str, dict[str, int]] = {}
    feature_metric_servers: dict[str, dict[str, set[str]]] = {}
    command_totals: dict[str, int] = {}
    command_servers: dict[str, set[str]] = {}
    component_totals: dict[str, int] = {}
    component_servers: dict[str, set[str]] = {}
    seen: set[tuple[str, str]] = set()

    for doc in docs:
        if not isinstance(doc, dict):
            continue
        gid = _guild_id(doc.get("guild_id"))
        day = doc.get("date")
        if (
            gid is None
            or not isinstance(day, str)
            or not _DATE_KEY.match(day)
            or day not in in_window
        ):
            continue
        if guild_id is not None and gid != guild_id:
            continue
        # One document per server per day; a stray duplicate must not count twice.
        if (gid, day) in seen:
            continue
        seen.add((gid, day))

        commands = _counts(doc.get("commands"))
        components = _counts(doc.get("components"))
        raw_features = _counts(doc.get("features"))

        doc_feature_sums: dict[str, int] = {}
        for raw_key, count in raw_features.items():
            parts = split_feature_key(raw_key)
            if parts is None:
                continue
            feat_key, metric_name = parts
            doc_feature_sums[feat_key] = doc_feature_sums.get(feat_key, 0) + count
            feature_totals[feat_key] = feature_totals.get(feat_key, 0) + count
            feature_servers.setdefault(feat_key, set()).add(gid)
            m_totals = feature_metric_totals.setdefault(feat_key, {})
            m_totals[metric_name] = m_totals.get(metric_name, 0) + count
            feature_metric_servers.setdefault(feat_key, {}).setdefault(metric_name, set()).add(gid)

        if doc_feature_sums:
            gf = guild_features.setdefault(gid, {})
            for feat_key, count in doc_feature_sums.items():
                gf[feat_key] = gf.get(feat_key, 0) + count

        if feature is not None:
            day_total = doc_feature_sums.get(feature, 0)
        else:
            # One unit: every command and component use (``total``) plus every event a
            # domain hook recorded (``event_total``). ``feature_total`` is never added: a
            # mapped feature mirrors a click already in ``total``. A document written before
            # ``event_total`` existed has none, so that day counts its interactions only.
            interactions = _count(doc.get("total"))
            if interactions is None:
                interactions = sum(commands.values()) + sum(components.values())
            day_total = interactions + (_count(doc.get("event_total")) or 0)

        daily[day] += day_total
        if day_total > 0 or feature is None:
            by_guild[gid] = by_guild.get(gid, 0) + day_total
        for name, count in commands.items():
            command_totals[name] = command_totals.get(name, 0) + count
            command_servers.setdefault(name, set()).add(gid)
        for name, count in components.items():
            component_totals[name] = component_totals.get(name, 0) + count
            component_servers.setdefault(name, set()).add(gid)

    agg_features: dict[str, FeatureAggregate] = {}
    for feat_key, total_count in feature_totals.items():
        agg_features[feat_key] = FeatureAggregate(
            total=total_count,
            servers=len(feature_servers.get(feat_key, ())),
            metrics=_features(
                feature_metric_totals.get(feat_key, {}),
                feature_metric_servers.get(feat_key, {}),
            ),
        )

    return UsageWindow(
        days=days,
        dates=dates,
        recorded=recorded,
        total=sum(daily.values()),
        daily=daily,
        by_guild=by_guild,
        guild_features=guild_features,
        features=agg_features,
        commands=_features(command_totals, command_servers),
        components=_features(component_totals, component_servers),
    )


async def usage(
    days: int,
    guild_id: str | None = None,
    feature: str | None = None,
) -> UsageWindow:
    """Usage over the last ``days`` UTC days, for every server or one, optionally one feature."""
    dates = tuple(window_dates(days))
    return await _cached(
        ("usage", days, guild_id, feature, dates[-1]),
        lambda: _load_usage(days, guild_id, feature, dates),
    )


def _ranked(features: dict[str, tuple[int, int]]) -> list[dict[str, Any]]:
    rows = [
        {"name": name, "count": count, "servers": servers}
        for name, (count, servers) in features.items()
    ]
    rows.sort(key=lambda r: (-r["count"], r["name"]))
    return rows


def _ranked_features(features: dict[str, FeatureAggregate]) -> list[dict[str, Any]]:
    rows = [
        {
            "key": key,
            "total": agg.total,
            "servers": agg.servers,
            "metrics": _ranked(agg.metrics),
        }
        for key, agg in features.items()
    ]
    rows.sort(key=lambda r: (-r["total"], r["key"]))
    return rows


async def usage_answer(
    days: int,
    guild_id: str | None,
    feature: str | None = None,
) -> dict[str, Any]:
    """``GET /api/staff/usage``: the window, summed, with every day present."""
    window = await usage(days, guild_id, feature)
    entries = await _directory_or_empty()
    present_count = sum(1 for e in entries if e.present) if entries else None
    if not window.recorded:
        return {
            "days": days,
            "feature": feature,
            "total": None,
            "active_server_count": present_count,
            "daily": [],
            "features": [],
            "commands": [],
            "components": [],
            "top_servers": [],
        }
    names = {entry.guild_id: entry.name for entry in entries}
    top = sorted(window.by_guild.items(), key=lambda item: (-item[1], item[0]))
    return {
        "days": days,
        "feature": feature,
        "total": window.total,
        "active_server_count": present_count,
        "daily": [{"date": d, "total": window.daily[d]} for d in window.dates],
        "features": _ranked_features(window.features),
        "commands": _ranked(window.commands),
        "components": _ranked(window.components),
        "top_servers": [
            {"guild_id": gid, "name": names.get(gid), "total": total}
            for gid, total in top[:TOP_SERVERS]
            if total > 0
        ],
    }


async def _directory_or_empty() -> list[DirectoryEntry]:
    """The directory for labelling only: a failed read leaves names unknown, nothing more."""
    try:
        return await directory()
    except StatsUnavailable:
        return []


# ── The server list ──────────────────────────────────────────────────────────


async def servers_answer() -> dict[str, Any]:
    """``GET /api/staff/servers``: present servers with exactly the documented keys."""
    entries = await directory()
    if not entries:
        # The bot has not filled the directory yet: nothing is known, not "no servers".
        return {"servers": [], "left_count": None, "available_features": []}
    window = await usage(SERVER_USAGE_DAYS)

    rows = []
    seen_features: set[str] = set()
    for entry in entries:
        if not entry.present:
            continue
        feats = dict(window.guild_features.get(entry.guild_id, {})) if window.recorded else {}
        seen_features.update(feats)
        rows.append({
            "guild_id": entry.guild_id,
            "name": entry.name,
            "icon_url": entry.icon_url,
            "member_count": entry.member_count,
            "first_seen_at": entry.first_seen_at,
            "usage_30d": window.by_guild.get(entry.guild_id, 0) if window.recorded else None,
            "features_30d": feats,
        })
    rows.sort(
        key=lambda r: (-(r["usage_30d"] or 0), (r["name"] or "").casefold(), r["guild_id"])
    )
    available = sorted(
        seen_features,
        key=lambda k: (-(window.features[k].total if k in window.features else 0), k),
    )
    return {
        "servers": rows,
        "left_count": sum(1 for e in entries if not e.present),
        "available_features": available,
    }


# ── The summary and the responsibilities registry ────────────────────────────


@dataclass(frozen=True)
class StaffItem:
    """One responsibility: something that needs a person, shown to whoever holds it.

    The next staff item is one more entry in ``STAFF_ITEMS``."""
    id: str
    label: str
    permission: str
    path: str
    #: How many are waiting; None when it could not be counted.
    count: Callable[[], Awaitable[int | None]]


#: Stygian-Relay has no "Needs attention" items yet.
STAFF_ITEMS: tuple[StaffItem, ...] = ()


def relay_permissions(permissions: frozenset[str]) -> frozenset[str]:
    """The staff permissions in ``permissions`` that belong to Stygian-Relay."""
    return frozenset(p for p in permissions if p.startswith(STAFF_PERMISSION_PREFIX))


async def summary_answer(permissions: frozenset[str]) -> dict[str, Any]:
    """``GET /api/staff/summary``: the headline counts and this person's responsibilities.

    Server and member counts are only counts, so every Stygian-Relay staff member sees them.
    A directory that cannot be read, or is still empty, leaves them None; nothing here is
    allowed to fail the whole answer."""
    servers = members = members_known_for = None
    try:
        entries = await directory()
    except StatsUnavailable:
        entries = []
    if entries:
        present = [e for e in entries if e.present]
        known = [e.member_count for e in present if e.member_count is not None]
        servers = len(present)
        members_known_for = len(known)
        members = sum(known) if known else None

    items = []
    for item in STAFF_ITEMS:
        if item.permission not in permissions:
            continue
        items.append({
            "id": item.id,
            "label": item.label,
            "count": await item.count(),
            "path": item.path,
        })

    return {
        "permissions": sorted(permissions),
        "servers": servers,
        "members": members,
        "members_known_for": members_known_for,
        "items": items,
    }
