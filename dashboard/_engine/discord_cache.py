# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""TTL + single-flight caches for bot-token Discord API reads.

Promoted from the near-identical blocks in TheCodex's and ImperialReminder's
``routers/dashboard.py``: every dashboard needs the same four reads (which guilds
is the bot in, the bot's own id for the invite URL, a guild's text channels, a
guild's assignable roles), each cached with a short TTL and a single-flight lock
so concurrent requests cannot stampede the Discord API into 429s.

Reads bot credentials from the seam (``config.BOT_TOKEN`` / ``config.DISCORD_API_BASE``)
at call time. All methods are fail-soft: on a Discord error they log, return the
last cached value (or an empty result), and never raise - the caller decides
whether an empty result is a 503. Per-guild caches are BOUNDED (oldest-entry
eviction) so a many-guild deployment cannot grow them without limit.

Usage (in a bot's ``routers/dashboard.py``)::

    from dashboard._engine.discord_cache import discord_cache

    bot_guild_ids = await discord_cache.bot_guild_ids()
    channels = await discord_cache.guild_text_channels(guild_id)
    roles = await discord_cache.guild_roles(guild_id)
    bot_id = await discord_cache.bot_id()

A fresher bot guild list (added 2026-12-19, additive; the call above is unchanged)::

    # A cached list older than max_age is fetched again. max_age is raised to
    # _GUILDS_MIN_REFRESH (15 s), and the floor counts ATTEMPTS, so a Discord
    # outage cannot turn every request into a new Discord call. It never
    # lengthens the 300 s TTL.
    bot_guild_ids = await discord_cache.bot_guild_ids(max_age=0)

Settings validation (added 2026-09-13, additive - the picker payloads above are
unchanged)::

    role = await discord_cache.guild_role(guild_id, role_id)      # managed / mentionable
    perms = await discord_cache.bot_channel_permissions(guild_id, channel_id)
    missing = missing_permissions(perms, ["view_channel", "send_messages"])

Create support (added 2026-11-20, additive; used by ``discord_objects.py``)::

    perms = await discord_cache.bot_guild_permissions(guild_id)
    raw = await discord_cache.guild_channels_raw(guild_id)   # with overwrites
    discord_cache.invalidate_guild(guild_id)                 # after a create

Invite and grant freshness (added 2026-12-20, additive; nothing above changes)::

    # Is the bot in THIS server? Asks Discord about that one server (GET
    # /guilds/{id}); True / False, or None when there was no answer. Each answer
    # is kept _PRESENCE_TTL (10 s) per server and concurrent asks share one call.
    # True also joins the cached bot server list, so every route sees it at once;
    # False (2026-12-24) takes the server out of it the same way. None changes
    # nothing.
    present = await discord_cache.bot_in_guild(guild_id)

    # The bot server list no older than _GUILDS_MIN_REFRESH (15 s; 2026-12-24, so a
    # server the bot was removed from stops reading "bot present" within about 15 s
    # instead of up to 300 s; at most one list call per 15 s per process, the last
    # good list on a failure) plus every candidate missing from it that bot_in_guild
    # confirms: at most max_checks Discord calls (a cached answer is free),
    # oldest-asked first, so repeated calls work through a long candidate list
    # instead of re-asking the first few. A kept True still counts for its 10 s
    # when a newer list lacks the server (Discord's list can lag an invite).
    # ``prefer`` (optional) puts those ids first, e.g. the server an invite was
    # just opened for. A bot's GET /guilds passes "servers the member manages that
    # the bot list lacks" (freshness.bot_guild_ids_for_session).
    ids = await discord_cache.bot_guild_ids_with(candidates, max_checks=5)

    # After a grant: drop that server's cached channels, roles, members (the bot's
    # own record included), features and presence answer, so the new permission
    # shows at once. At most once per _FORGET_MIN_INTERVAL (10 s) per server;
    # False when it was skipped for that reason.
    discord_cache.forget_guild(guild_id)

Age restriction (added 2026-12-25, additive; the picker payloads do not carry it)::

    # True / False, or None when the channel list could not be read or the channel
    # is not in it (Discord's channel list holds no threads, so a thread is None).
    restricted = await discord_cache.channel_is_age_restricted(guild_id, channel_id)

Finding members (added 2026-12-29, additive; used by ``members.py``). Neither answer is
cached, and no log line of theirs holds a name, an id or a request address::

    # Members whose username or nickname starts with the text; None when Discord could
    # not be asked, which an empty list never means.
    members = await discord_cache.search_members(guild_id, "ali", limit=10)
    # The same rows by id, those not in the server, and those nobody could ask about.
    found, gone, unknown = await discord_cache.find_members(guild_id, ["1", "2"])
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlencode

import httpx

from dashboard import config as _config

logger = logging.getLogger("dashboard.discord_cache")

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# What a request that never got an answer raises (no connection, a timeout, a broken
# transfer). Named once here so the readers below can answer "could not be read" for it.
_TRANSPORT_ERRORS = (httpx.HTTPError,)

# TTLs match the values every dashboard already used.
_GUILDS_TTL = 300.0  # bot guild list + bot id
# Floor on bot_guild_ids(max_age=...): no caller can make the dashboard ask Discord for
# the bot's guild list more than once per this many seconds (counted from the last
# ATTEMPT, so a failing Discord is not asked again on every request).
_GUILDS_MIN_REFRESH = 15.0
_RESOURCE_TTL = 60.0  # per-guild channels/roles/members
_MAX_MEMBER_ENTRIES = 2000  # guild:user pairs; one page of names is a few dozen at most
_MAX_GUILD_ENTRIES = 512  # bound on the per-guild caches (oldest evicted)
# bot_in_guild (2026-12-20): how long one server's answer is kept, positive,
# negative or "no answer" alike, so a failing Discord is not asked on every request.
_PRESENCE_TTL = 10.0
# bot_guild_ids_with: most presence asks in flight at once for one call.
_PRESENCE_CONCURRENCY = 3
# forget_guild: at most one drop per server per this many seconds.
_FORGET_MIN_INTERVAL = 10.0
# Member lookups (find_members): how many run at once, and the longest one rate limit
# answer is waited out while an admin watches the page.
_MEMBER_CONCURRENCY = 3
_MEMBER_MAX_WAIT = 5.0
# Discord's 404 codes that are about the person (Unknown Member, Unknown User). A 404 with
# any other code (Unknown Guild) says nothing about whether they are in the server.
_NOT_A_MEMBER_CODES = (10007, 10013)
# Discord's answers to GET /guilds/{id} that mean "the bot is not in that server":
# 403 Missing Access (a real server the bot is not in), 404 Unknown Guild.
_NOT_IN_GUILD_STATUSES = (403, 404)
# What a cached channel row keeps that the picker payload (guild_channels) does not carry.
_INTERNAL_CHANNEL_KEYS = ("permission_overwrites", "nsfw")
# Discord's thread channel types: announcement, public and private threads.
_THREAD_TYPES = (10, 11, 12)


# Discord permission bits used by settings validation (discord.com/developers/docs/topics/permissions).
PERMISSION_BITS: Dict[str, int] = {
    "kick_members": 1 << 1,
    "ban_members": 1 << 2,
    "administrator": 1 << 3,
    "manage_channels": 1 << 4,
    "manage_guild": 1 << 5,
    "add_reactions": 1 << 6,
    "view_channel": 1 << 10,
    "send_messages": 1 << 11,
    "manage_messages": 1 << 13,
    "embed_links": 1 << 14,
    "attach_files": 1 << 15,
    "read_message_history": 1 << 16,
    "mention_everyone": 1 << 17,
    # EcomRebuild's Weekly Active Counter category needs it (the bot manages and
    # locks a voice channel there); added 2026-12-17.
    "connect": 1 << 20,
    "manage_roles": 1 << 28,
    "manage_threads": 1 << 34,
    "create_public_threads": 1 << 35,
    # TheHost's Game Category needs it (private game threads); added 2026-11-21 so a
    # dashboard can check it like any other permission instead of raising a KeyError.
    "create_private_threads": 1 << 36,
    "send_messages_in_threads": 1 << 38,
}
_ALL_PERMISSIONS = (1 << 53) - 1


def permission_label(name: str, where: str = "server") -> str:
    """Discord's own label for a permission, as the place the admin changes it shows it
    (owner ruling 2026-12-20, "Discord's wording"): ``where="server"`` is Server Settings >
    Roles ("Manage Channels", "View Channels", "Kick, Approve, and Reject Members"),
    ``where="channel"`` a channel's or category's own settings ("Manage Channel",
    "View Channel", "Manage Permissions"). One table for the fleet, the permission core's
    (``storage.permissions.bits.display``), so the dashboard and the admin panel cannot
    word a permission differently. Imported here, not at module level: the engine's own
    tests load this module without a ``storage`` package, and every dashboard image
    carries the bot's ``storage``."""
    from storage.permissions.bits import display

    return display(name, where)


# Permissions a role the bot hands out must not carry (owner ruling 2026-11-20).
# The same list as admin_engine/permission_checks.py DANGEROUS_ROLE_PERMISSIONS,
# which explains why; a test pins the two together.
DANGEROUS_ROLE_PERMISSIONS: tuple = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
)


def dangerous_role_permissions(role_perms: Optional[int]) -> List[str]:
    """Readable names of the dangerous permissions in a role's permission bits."""
    if not role_perms:
        return []
    return [
        permission_label(p) for p in DANGEROUS_ROLE_PERMISSIONS
        if int(role_perms) & PERMISSION_BITS[p]
    ]


def compute_channel_permissions(
    guild_id: str,
    roles: List[dict],
    member_id: str,
    member_role_ids: List[str],
    overwrites: List[dict],
) -> int:
    """A member's effective permissions in one channel, per Discord's documented order.

    ``roles`` are raw role dicts carrying ``id`` and ``permissions`` (the @everyone
    role's id is the guild id); ``overwrites`` are the channel's raw
    ``permission_overwrites`` (``id``, ``type`` 0 role / 1 member, ``allow``, ``deny``).
    Guild owners are not handled: this is for checking what a BOT can do.
    """
    guild_id = str(guild_id)
    by_id = {str(r["id"]): int(r.get("permissions") or 0) for r in roles}
    member_roles = {str(r) for r in member_role_ids}

    perms = by_id.get(guild_id, 0)
    for rid in member_roles:
        perms |= by_id.get(rid, 0)
    if perms & PERMISSION_BITS["administrator"]:
        return _ALL_PERMISSIONS

    ow = {str(o["id"]): o for o in (overwrites or [])}
    everyone = ow.get(guild_id)
    if everyone:
        perms &= ~int(everyone.get("deny") or 0)
        perms |= int(everyone.get("allow") or 0)

    allow = deny = 0
    for o in overwrites or []:
        if int(o.get("type", 0)) == 0 and str(o["id"]) in member_roles:
            allow |= int(o.get("allow") or 0)
            deny |= int(o.get("deny") or 0)
    perms &= ~deny
    perms |= allow

    member = ow.get(str(member_id))
    if member and int(member.get("type", 1)) == 1:
        perms &= ~int(member.get("deny") or 0)
        perms |= int(member.get("allow") or 0)
    return perms


def missing_permissions(perms: Optional[int], names: List[str]) -> List[str]:
    """The names in ``names`` that ``perms`` lacks. Empty when ``perms`` is None
    (could not be computed): callers fail open, like the other lookups here."""
    if perms is None:
        return []
    return [n for n in names if not perms & PERMISSION_BITS[n]]


def _token() -> str:
    return getattr(_config, "BOT_TOKEN", "") or ""


def _is_snowflake(value: str) -> bool:
    """ASCII digits only: what a Discord id looks like, and nothing that could
    change the path of a Discord URL it is put into."""
    return bool(value) and value.isascii() and value.isdigit()


def _api_base() -> str:
    return getattr(_config, "DISCORD_API_BASE", "https://discord.com/api/v10")


async def _get_retrying_429(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """One GET with a single 429 retry; the response whatever its status."""
    headers = {"Authorization": f"Bot {_token()}"}
    resp = await client.get(url, headers=headers)
    if resp.status_code == 429:
        retry_after = float(resp.headers.get("Retry-After", "2"))
        logger.info("Discord rate-limited on %s, retrying in %.1fs", url, retry_after)
        await asyncio.sleep(retry_after)
        resp = await client.get(url, headers=headers)
    return resp


async def _get_with_retry(client: httpx.AsyncClient, url: str) -> Optional[httpx.Response]:
    """One GET with a single 429 retry. Returns None on non-200, and None when the
    request itself failed (no connection, a timeout), so every reader's "could not be
    read" answer covers Discord being unreachable too. Until 2026-12-23 that case raised
    through the reader and the page answered a 500."""
    try:
        resp = await _get_retrying_429(client, url)
    except _TRANSPORT_ERRORS as exc:  # no connection, a timeout: no answer
        logger.warning("Discord GET %s failed: %s", url, type(exc).__name__)
        return None
    if resp.status_code != 200:
        logger.warning("Discord GET %s failed: %s", url, resp.status_code)
        return None
    # A 200 whose body is not JSON (a proxy or challenge page in front of Discord) is
    # no answer either: every reader parses the body, and until 2026-12-23 that parse
    # raised through the reader and the page answered a 500.
    try:
        resp.json()
    except ValueError:
        logger.warning("Discord GET %s answered 200 with a body that is not JSON", url)
        return None
    return resp


async def _ask_about_members(client: httpx.AsyncClient, url: str) -> Optional[Tuple[int, Any]]:
    """One GET about members as ``(status, parsed body)``, or None for no usable answer.

    Apart from ``_get_with_retry`` because that one logs the address, which here holds the
    typed name or a member's id: these lines say only what went wrong."""
    headers = {"Authorization": f"Bot {_token()}"}
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", "2"))
            if not 0 <= wait <= _MEMBER_MAX_WAIT:
                logger.info("Discord rate-limited a member lookup for %.1fs, not waiting", wait)
                return None
            await asyncio.sleep(wait)
            resp = await client.get(url, headers=headers)
        status, body = resp.status_code, resp.json()
    except _TRANSPORT_ERRORS as exc:
        logger.warning("Discord member lookup failed: %s", type(exc).__name__)
        return None
    except ValueError:  # a body that is not JSON, or an unreadable Retry-After
        logger.warning("Discord member lookup got an unreadable answer")
        return None
    if status not in (200, 404):
        logger.warning("Discord member lookup failed: %s", status)
    return status, body


def _member_row(raw: Any) -> Optional[dict]:
    """``{"id", "display_name", "username"}`` from Discord's member object, or None. The
    name as ``DiscordApiCache.guild_member`` picks it."""
    user = raw.get("user") if isinstance(raw, dict) else None
    if not isinstance(user, dict) or not user.get("id"):
        return None
    username = str(user.get("username") or "")
    return {
        "id": str(user["id"]),
        "display_name": str(raw.get("nick") or user.get("global_name") or username),
        "username": username,
    }


class _BoundedTTLMap:
    """guild_id -> {"data": ..., "ts": float}, evicting the oldest past a size cap."""

    def __init__(self, max_entries: int, ttl: float):
        self._map: Dict[str, Dict[str, Any]] = {}
        self._max = max_entries
        self._ttl = ttl

    def get(self, key: str) -> Optional[Any]:
        entry = self._map.get(key)
        if entry and time.monotonic() - entry["ts"] < self._ttl:
            return entry["data"]
        return None

    def pop(self, key: str) -> None:
        self._map.pop(key, None)

    def pop_prefix(self, prefix: str) -> None:
        """Drop every entry whose key starts with ``prefix`` (fresh or not)."""
        for key in [k for k in self._map if k.startswith(prefix)]:
            self._map.pop(key, None)

    def set(self, key: str, data: Any) -> None:
        if key not in self._map and len(self._map) >= self._max:
            oldest = min(self._map, key=lambda k: self._map[k]["ts"])
            self._map.pop(oldest, None)
        self._map[key] = {"data": data, "ts": time.monotonic()}


class DiscordApiCache:
    """The four shared bot-token reads, TTL-cached and single-flighted."""

    def __init__(self):
        self._bot_guilds: Set[str] = set()
        self._bot_guilds_ts = 0.0
        # When the last ask for the guild list ENDED, success or not. Only the
        # max_age floor reads it; _bot_guilds_ts still moves on success alone.
        self._bot_guilds_attempt_ts: Optional[float] = None
        self._bot_guilds_lock = asyncio.Lock()

        self._bot_id: Optional[str] = None
        self._bot_id_ts = 0.0
        self._bot_id_lock = asyncio.Lock()

        self._channels = _BoundedTTLMap(_MAX_GUILD_ENTRIES, _RESOURCE_TTL)
        self._roles = _BoundedTTLMap(_MAX_GUILD_ENTRIES, _RESOURCE_TTL)
        # Single-member lookups, keyed "guild:user". Same TTL as the other per-guild
        # resources; a miss (left the guild, bad id) is cached too so a page that shows
        # many names does not re-ask Discord for the same absent member on every render.
        self._members = _BoundedTTLMap(_MAX_MEMBER_ENTRIES, _RESOURCE_TTL)
        # Guild feature flags (guild_features, 2026-11-20); change only with boosts.
        self._features = _BoundedTTLMap(_MAX_GUILD_ENTRIES, _GUILDS_TTL)
        # bot_in_guild answers (2026-12-20), each stored as ("answer", True/False/None)
        # so a kept "no answer" is told apart from a miss.
        self._presence = _BoundedTTLMap(_MAX_GUILD_ENTRIES, _PRESENCE_TTL)
        # When each server's presence was last asked of Discord (monotonic), so
        # bot_guild_ids_with asks the longest-unasked candidates first. Bounded.
        self._presence_asked = _BoundedTTLMap(_MAX_GUILD_ENTRIES, float("inf"))
        # forget_guild's throttle: a fresh entry means "dropped less than 10 s ago".
        self._forgotten = _BoundedTTLMap(_MAX_GUILD_ENTRIES, _FORGET_MIN_INTERVAL)
        # Per-guild single-flight locks; pruned alongside the caches by virtue of
        # being recreated rarely (a lock per active guild, bounded in practice by
        # the caches above - stale locks are just idle asyncio.Lock objects).
        self._resource_locks: Dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    # -- bot guild list ---------------------------------------------------------

    def _bot_guilds_answer_cached(self, now: float, max_age: Optional[float]) -> bool:
        """True when this call is answered from the cache without asking Discord.

        ``max_age=None`` is the plain 300 s TTL. With ``max_age`` the list must be
        younger than ``max_age`` (raised to ``_GUILDS_MIN_REFRESH``, never past
        the TTL), unless Discord was already asked less than ``_GUILDS_MIN_REFRESH``
        ago: then the cache answers whatever it holds, the last good list after a
        failure (stale-on-error)."""
        if max_age is None:
            return bool(self._bot_guilds) and now - self._bot_guilds_ts < _GUILDS_TTL
        if (
            self._bot_guilds_attempt_ts is not None
            and now - self._bot_guilds_attempt_ts < _GUILDS_MIN_REFRESH
        ):
            return True
        limit = min(max(_GUILDS_MIN_REFRESH, float(max_age)), _GUILDS_TTL)
        return bool(self._bot_guilds) and now - self._bot_guilds_ts < limit

    async def bot_guild_ids(self, max_age: Optional[float] = None) -> Set[str]:
        """The set of guild ids the bot is in (paginated; stale-on-error).

        ``max_age`` (seconds, optional): refetch when the cached list is older than
        this. Floored at ``_GUILDS_MIN_REFRESH`` per attempt; see
        ``_bot_guilds_answer_cached``. Omitted, the call is the plain 300 s cache."""
        if not _token():
            return set()
        now = time.monotonic()
        if self._bot_guilds_answer_cached(now, max_age):
            return self._bot_guilds

        async with self._bot_guilds_lock:
            now = time.monotonic()
            if self._bot_guilds_answer_cached(now, max_age):
                return self._bot_guilds

            # The attempt is stamped when it ENDS (success, failure or raise): a
            # max_age caller that arrives while it is in flight then waits on the
            # lock for its answer instead of being handed the old list.
            try:
                guild_ids: Set[str] = set()
                after = "0"
                async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                    while True:
                        url = f"{_api_base()}/users/@me/guilds?limit=200&after={after}"
                        resp = await _get_with_retry(client, url)
                        if resp is None:
                            return self._bot_guilds or guild_ids
                        guilds = resp.json()
                        if not guilds:
                            break
                        for g in guilds:
                            guild_ids.add(g["id"])
                        if len(guilds) < 200:
                            break
                        after = guilds[-1]["id"]

                self._bot_guilds = guild_ids
                self._bot_guilds_ts = now
                return guild_ids
            finally:
                self._bot_guilds_attempt_ts = time.monotonic()

    # -- one server's presence (added 2026-12-20, additive) ------------------------
    #
    # The process-wide max_age floor above is shared by every request, so the page
    # load just before an invite (or another member) can leave the post-invite check
    # with the stale list. These ask about ONE server instead, which is what an
    # invite changes, and keep that answer per server.

    async def _ask_presence(self, guild_id: str) -> Optional[bool]:
        """GET /guilds/{id} with the bot token: True on 200, False on 403/404, None
        on any other status or when the request itself failed."""
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await _get_retrying_429(client, f"{_api_base()}/guilds/{guild_id}")
        except Exception as exc:  # transport error, timeout: no answer
            logger.warning(
                "Discord presence check for guild %s failed: %s", guild_id, type(exc).__name__
            )
            return None
        if resp.status_code == 200:
            return True
        if resp.status_code in _NOT_IN_GUILD_STATUSES:
            return False
        logger.warning(
            "Discord presence check for guild %s answered %s", guild_id, resp.status_code
        )
        return None

    async def bot_in_guild(self, guild_id: str) -> Optional[bool]:
        """Whether the bot is in this one server, asked of Discord directly.

        True / False, or None when Discord gave no answer (an error status other
        than 403/404, a network failure, no bot token). Every answer, None
        included, is kept ``_PRESENCE_TTL`` seconds per server, and concurrent
        asks for the same server share one call. True also adds the server to the
        cached bot server list (without moving its timestamp), so every other
        route sees it at once; False takes it out of that list the same way
        (2026-12-24), so a removal shows at once too. None changes nothing. An id
        that is not a Discord id is False, unasked (and changes nothing)."""
        guild_id = str(guild_id)
        if not _is_snowflake(guild_id):
            return False
        if not _token():
            return None
        hit = self._presence.get(guild_id)
        if hit is not None:
            return hit[1]
        async with self._resource_locks[f"p:{guild_id}"]:
            hit = self._presence.get(guild_id)
            if hit is not None:
                return hit[1]
            answer = await self._ask_presence(guild_id)
            self._presence.set(guild_id, ("answer", answer))
            self._presence_asked.set(guild_id, time.monotonic())
            if answer:
                # A new set, never an in-place add: bot_guild_ids hands its set
                # out by reference.
                self._bot_guilds = self._bot_guilds | {guild_id}
            elif answer is False and guild_id in self._bot_guilds:
                # The same for a removal: a new set, never an in-place discard.
                self._bot_guilds = self._bot_guilds - {guild_id}
            return answer

    async def bot_guild_ids_with(
        self,
        candidates: Iterable[str],
        max_checks: int = 5,
        prefer: Iterable[str] = (),
    ) -> Set[str]:
        """The bot server list plus each candidate missing from it that
        ``bot_in_guild`` confirms. Always a new set.

        The list is read with ``max_age=_GUILDS_MIN_REFRESH`` (2026-12-24; it was
        the plain 300 s cache), so it is never more than about 15 s old: a server
        the bot was removed from drops out within that, while the floor still
        allows at most one list call per 15 s per process and a failed fetch
        answers the last good list. A candidate missing from the list with a kept
        True answer is still counted for its 10 s, so a refetch that does not yet
        list a server just invited to cannot hide it. A candidate with a kept
        presence answer costs nothing; the rest are asked, at most ``max_checks``
        of them per call and at most ``_PRESENCE_CONCURRENCY`` at once, the ones in
        ``prefer`` first and then the longest-unasked, so repeated calls work
        through a long list. ``prefer`` only orders candidates: an id that is not a
        candidate is never asked."""
        listed = set(await self.bot_guild_ids(max_age=_GUILDS_MIN_REFRESH))
        if not _token():
            return listed
        preferred = {str(g) for g in prefer}
        confirmed: Set[str] = set()
        to_ask: List[str] = []
        seen: Set[str] = set()
        for gid in candidates:
            gid = str(gid)
            if gid in listed or gid in seen or not _is_snowflake(gid):
                continue
            seen.add(gid)
            hit = self._presence.get(gid)
            if hit is None:
                to_ask.append(gid)
            elif hit[1]:
                confirmed.add(gid)

        def _order(gid: str) -> tuple:
            asked = self._presence_asked.get(gid)
            return (gid not in preferred, float("-inf") if asked is None else asked)

        to_ask.sort(key=_order)  # stable: never-asked ones keep the caller's order
        to_ask = to_ask[: max(0, int(max_checks))]
        if to_ask:
            gate = asyncio.Semaphore(_PRESENCE_CONCURRENCY)

            async def _one(gid: str) -> Optional[bool]:
                async with gate:
                    return await self.bot_in_guild(gid)

            answers = await asyncio.gather(*(_one(g) for g in to_ask))
            confirmed.update(g for g, a in zip(to_ask, answers) if a is True)
        return listed | confirmed

    # -- bot id (invite URL) ----------------------------------------------------

    async def bot_id(self) -> Optional[str]:
        """The bot's own user id (for building the invite URL). None on failure."""
        if not _token():
            return None
        now = time.monotonic()
        if self._bot_id and now - self._bot_id_ts < _GUILDS_TTL:
            return self._bot_id

        async with self._bot_id_lock:
            now = time.monotonic()
            if self._bot_id and now - self._bot_id_ts < _GUILDS_TTL:
                return self._bot_id
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await _get_with_retry(client, f"{_api_base()}/users/@me")
                if resp is None:
                    return self._bot_id
                self._bot_id = resp.json()["id"]
                self._bot_id_ts = now
                return self._bot_id

    # -- per-guild resources ----------------------------------------------------

    async def guild_channels(self, guild_id: str, types: tuple = (0,)) -> List[dict]:
        """Guild channels filtered to ``types``, sorted by position.

        The RAW channel list (all types, with ``parent_id``) is what's cached,
        so different callers can request different type filters (text-only
        pickers vs category+text panels like TheHost's ``game_category_id``
        select) off one fetch. Returns a NEW list per call - callers may
        re-sort freely. Empty list on failure.
        """
        guild_id = str(guild_id)
        raw = self._channels.get(guild_id)
        if raw is None:
            async with self._resource_locks[f"c:{guild_id}"]:
                raw = self._channels.get(guild_id)
                if raw is None:
                    if not _token():
                        return []
                    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                        resp = await _get_with_retry(
                            client, f"{_api_base()}/guilds/{guild_id}/channels"
                        )
                        if resp is None:
                            return []
                    raw = [
                        {
                            "id": ch["id"],
                            "name": ch["name"],
                            "type": ch["type"],
                            "parent_id": ch.get("parent_id"),
                            "position": ch.get("position", 0),
                            "permission_overwrites": ch.get("permission_overwrites") or [],
                            "nsfw": bool(ch.get("nsfw", False)),
                        }
                        for ch in resp.json()
                    ]
                    self._channels.set(guild_id, raw)

        # Overwrites (bot_channel_permissions) and the age restriction
        # (channel_is_age_restricted) stay internal; the picker payload keeps its
        # original shape.
        channels = [
            {k: v for k, v in ch.items() if k not in _INTERNAL_CHANNEL_KEYS}
            for ch in raw if ch["type"] in types
        ]
        channels.sort(key=lambda c: c["position"])
        return channels

    async def guild_member(self, guild_id: str, user_id: str) -> Optional[dict]:
        """One guild member as ``{"id", "display_name", "username"}``, or ``None``.

        ``display_name`` follows discord.py's ``Member.display_name`` precedence: guild
        nickname, then global display name, then username. A plain REST fetch that
        needs no privileged intent. ``None`` when the member is not in the guild, the id
        is malformed, or Discord cannot be reached - callers fall back to whatever
        name they already hold.
        """
        guild_id = str(guild_id)
        user_id = str(user_id)
        if not user_id.isdigit():
            return None
        key = f"{guild_id}:{user_id}"
        hit = self._members.get(key)
        if hit is not None:
            return hit or None
        async with self._resource_locks[f"m:{key}"]:
            hit = self._members.get(key)
            if hit is not None:
                return hit or None
            if not _token():
                return None
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await _get_with_retry(
                    client, f"{_api_base()}/guilds/{guild_id}/members/{user_id}"
                )
            if resp is None:
                self._members.set(key, {})
                return None
            raw = resp.json()
            user = raw.get("user") or {}
            member = {
                "id": str(user.get("id") or user_id),
                "display_name": (
                    raw.get("nick") or user.get("global_name") or user.get("username") or ""
                ),
                "username": user.get("username") or "",
                "roles": [str(r) for r in raw.get("roles") or []],
            }
            self._members.set(key, member)
            return member

    async def search_members(self, guild_id: str, query: str, limit: int = 10) -> Optional[List[dict]]:
        """Members whose username or nickname starts with ``query`` (Discord's Search Guild
        Members, which needs no privileged intent), at most ``limit``, each ``{"id",
        "display_name", "username"}``. None when Discord could not be asked. Not cached."""
        guild_id, query = str(guild_id), str(query).strip()
        if not _is_snowflake(guild_id) or not query or not _token():
            return None
        params = urlencode({"query": query, "limit": max(1, min(int(limit), 1000))})
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            answer = await _ask_about_members(
                client, f"{_api_base()}/guilds/{guild_id}/members/search?{params}")
        if answer is None or answer[0] != 200 or not isinstance(answer[1], list):
            return None
        return [row for row in map(_member_row, answer[1]) if row is not None][:limit]

    async def find_members(
        self, guild_id: str, user_ids: Iterable[str],
    ) -> Tuple[List[dict], List[str], List[str]]:
        """``(found, gone, unknown)`` for these member ids, each in the order given.

        ``found`` are rows as ``search_members`` answers them. ``gone`` are ids Discord
        says are no member of this server. ``unknown`` are the ones it could not be asked
        about, which ``guild_member`` answers the same as a member who left. Not cached."""
        guild_id = str(guild_id)
        ids = list(dict.fromkeys(str(user_id) for user_id in user_ids))
        if not _is_snowflake(guild_id) or not _token():
            return [], [], ids
        slots = asyncio.Semaphore(_MEMBER_CONCURRENCY)
        silent = False  # no answer, or still rate limited: the ids waiting are not asked
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:

            async def _one(user_id: str) -> Any:
                nonlocal silent
                if not _is_snowflake(user_id):
                    return "gone"  # nobody can have it
                async with slots:
                    if silent:
                        return None
                    answer = await _ask_about_members(
                        client, f"{_api_base()}/guilds/{guild_id}/members/{user_id}")
                    silent = silent or answer is None or answer[0] == 429
                if answer is None:
                    return None
                status, body = answer
                if status == 200:
                    return _member_row(body)
                code = body.get("code") if isinstance(body, dict) else None
                return "gone" if status == 404 and code in _NOT_A_MEMBER_CODES else None

            answers = await asyncio.gather(*(_one(user_id) for user_id in ids))
        rows = list(zip(ids, answers))
        return ([a for _, a in rows if isinstance(a, dict)],
                [i for i, a in rows if a == "gone"],
                [i for i, a in rows if a is None])

    async def guild_text_channels(self, guild_id: str) -> List[dict]:
        """Text channels (type 0) sorted by position. Empty list on failure."""
        return await self.guild_channels(guild_id, types=(0,))

    async def _guild_roles_raw(self, guild_id: str) -> List[dict]:
        """Every role in the guild, @everyone included, with the fields validation
        needs (managed, mentionable, permissions). Empty list on failure."""
        guild_id = str(guild_id)
        cached = self._roles.get(guild_id)
        if cached is not None:
            return cached

        async with self._resource_locks[f"r:{guild_id}"]:
            cached = self._roles.get(guild_id)
            if cached is not None:
                return cached
            if not _token():
                return []
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await _get_with_retry(
                    client, f"{_api_base()}/guilds/{guild_id}/roles"
                )
                if resp is None:
                    return []
            roles = [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "color": r.get("color", 0),
                    "position": r.get("position", 0),
                    "managed": bool(r.get("managed", False)),
                    "mentionable": bool(r.get("mentionable", False)),
                    "permissions": int(r.get("permissions") or 0),
                }
                for r in resp.json()
            ]
            self._roles.set(guild_id, roles)
            return roles

    async def guild_roles(self, guild_id: str) -> List[dict]:
        """Assignable roles (position > 0, not managed) sorted by position.
        Empty list on failure."""
        raw = await self._guild_roles_raw(guild_id)
        roles = [
            {
                "id": r["id"],
                "name": r["name"],
                "color": r["color"],
                "position": r["position"],
            }
            for r in raw
            if r["position"] > 0 and not r["managed"]
        ]
        roles.sort(key=lambda r: r["position"])
        return roles

    async def guild_roles_all(self, guild_id: str) -> List[dict]:
        """Every role except @everyone, managed ones INCLUDED, sorted by position.

        For pickers that name a role a member already holds rather than one the bot
        hands out - a reward paid to whoever has Server Booster, say. ``guild_roles``
        drops managed roles because the bot cannot assign them; here that is not the
        question. Each entry carries ``managed`` so the page can say which is which.
        Empty list on failure."""
        raw = await self._guild_roles_raw(guild_id)
        roles = [
            {
                "id": r["id"],
                "name": r["name"],
                "color": r["color"],
                "position": r["position"],
                "managed": r["managed"],
            }
            for r in raw
            if str(r["id"]) != str(guild_id)
        ]
        roles.sort(key=lambda r: r["position"])
        return roles

    async def guild_role(self, guild_id: str, role_id: str) -> Optional[dict]:
        """One role with ``managed``/``mentionable``/``permissions``, or None when it is
        not in the guild or the roles could not be fetched."""
        for r in await self._guild_roles_raw(guild_id):
            if str(r["id"]) == str(role_id):
                return dict(r)
        return None

    async def bot_channel_permissions(self, guild_id: str, channel_id: str) -> Optional[int]:
        """The bot's effective permission bits in a channel, or None when any input
        (bot id, roles, the bot's member record, the channel) could not be fetched."""
        guild_id = str(guild_id)
        bot_id = await self.bot_id()
        if not bot_id:
            return None
        roles = await self._guild_roles_raw(guild_id)
        if not roles:
            return None
        member = await self.guild_member(guild_id, bot_id)
        if member is None:
            return None
        await self.guild_channels(guild_id, types=())  # warm the raw cache
        raw = self._channels.get(guild_id) or []
        channel = next((c for c in raw if str(c["id"]) == str(channel_id)), None)
        if channel is None:
            return None
        return compute_channel_permissions(
            guild_id, roles, bot_id, member.get("roles") or [],
            channel.get("permission_overwrites") or [],
        )

    # -- create support (added 2026-11-20, additive) ------------------------------
    #
    # Used by discord_objects.py, which lets a dashboard create a role or a channel
    # the way the admin panel's inline Create button does. Nothing above changes.

    async def guild_channels_raw(self, guild_id: str) -> List[dict]:
        """Every channel of every type, WITH ``permission_overwrites`` and ``nsfw``
        (age-restricted, a bool). A copy, so callers cannot mutate the cache. Empty
        list on failure."""
        guild_id = str(guild_id)
        await self.guild_channels(guild_id, types=())  # warm the raw cache
        return [dict(c) for c in (self._channels.get(guild_id) or [])]

    async def channel_is_age_restricted(self, guild_id: str, channel_id: str) -> Optional[bool]:
        """Whether a channel is age-restricted ("nsfw"), as Discord says now (off the
        same up-to-60 s channel list as the pickers). None when the list could not be
        read or the channel is not in it. Discord's channel list holds no threads, so
        a thread answers None today; a thread row, should one ever be listed, answers
        its parent's flag (a thread follows its parent channel), and None when the
        parent is not in the list."""
        rows = {str(c["id"]): c for c in await self.guild_channels_raw(guild_id)}
        channel = rows.get(str(channel_id))
        if channel and channel["type"] in _THREAD_TYPES and not channel["nsfw"]:
            channel = rows.get(str(channel["parent_id"]))
        return channel["nsfw"] if channel else None

    async def guild_roles_raw(self, guild_id: str) -> List[dict]:
        """Every role, @everyone included, with ``managed`` / ``permissions``. A copy.
        Empty list on failure."""
        return [dict(r) for r in await self._guild_roles_raw(guild_id)]

    async def bot_guild_permissions(self, guild_id: str) -> Optional[int]:
        """The bot's server-wide permission bits (@everyone plus its roles; all bits
        under Administrator), or None when the bot id, roles or the bot's member
        record could not be fetched."""
        guild_id = str(guild_id)
        bot_id = await self.bot_id()
        if not bot_id:
            return None
        roles = await self._guild_roles_raw(guild_id)
        if not roles:
            return None
        member = await self.guild_member(guild_id, bot_id)
        if member is None:
            return None
        # No overwrites: the server-wide value is the channel formula with none.
        return compute_channel_permissions(
            guild_id, roles, bot_id, member.get("roles") or [], [],
        )

    async def bot_member_role_ids(self, guild_id: str) -> Optional[List[str]]:
        """The bot's own role ids in a guild, or None when they could not be read."""
        bot_id = await self.bot_id()
        if not bot_id:
            return None
        member = await self.guild_member(str(guild_id), bot_id)
        if member is None:
            return None
        return list(member.get("roles") or [])

    async def guild_features(self, guild_id: str) -> Optional[List[str]]:
        """The guild's Discord feature flags (``GET /guilds/{id}`` ``features``), or
        None when they could not be read. Cached like the bot guild list (300 s):
        features change only with boosts or Community settings. Added 2026-11-20
        so a dashboard can tell whether a server may have a server tag
        (``GUILD_TAGS``); additive."""
        guild_id = str(guild_id)
        hit = self._features.get(guild_id)
        if hit is not None:
            return list(hit)
        async with self._resource_locks[f"f:{guild_id}"]:
            hit = self._features.get(guild_id)
            if hit is not None:
                return list(hit)
            if not _token():
                return None
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await _get_with_retry(client, f"{_api_base()}/guilds/{guild_id}")
            if resp is None:
                return None
            features = [str(f) for f in (resp.json().get("features") or [])]
            self._features.set(guild_id, features)
            return list(features)

    def invalidate_guild(self, guild_id: str) -> None:
        """Drop a guild's cached channels and roles, so the next picker read sees
        something the dashboard just created instead of a list up to 60 s old."""
        guild_id = str(guild_id)
        self._channels.pop(guild_id)
        self._roles.pop(guild_id)

    def forget_guild(self, guild_id: str) -> bool:
        """Drop everything cached about one server: channels, roles, members (the
        bot's own record included, which is what its permissions are read from),
        feature flags and the presence answer. For use after a permission grant, so
        the new permission shows at once instead of after up to 60 s.

        At most once per ``_FORGET_MIN_INTERVAL`` seconds per server, a cheap
        guard against a page that calls it in a loop; returns False when skipped
        for that reason, True when the caches were dropped."""
        guild_id = str(guild_id)
        if self._forgotten.get(guild_id) is not None:
            return False
        self._forgotten.set(guild_id, True)
        self._channels.pop(guild_id)
        self._roles.pop(guild_id)
        self._features.pop(guild_id)
        self._presence.pop(guild_id)
        self._members.pop_prefix(f"{guild_id}:")
        return True


# Module-level singleton - one cache per dashboard process.
discord_cache = DiscordApiCache()
