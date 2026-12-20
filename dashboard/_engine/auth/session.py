# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Session CRUD for the shared SharedSessions collection (cross-bot SSO).

Schema (shared across every EoS dashboard + main site):
    token            opaque random Mongo lookup id (token_urlsafe(48))
    user_id          Discord user id (string)
    user_data        Discord /users/@me payload
    guilds           Discord /users/@me/guilds payload (refreshed on staleness)
    access_token     OAuth access token (server-side only; never returned to client)
    refresh_token    OAuth refresh token (rotates on each refresh)
    token_expires_at when the access token expires (UTC datetime, may be None)
    guilds_fetched_at, created_at, last_accessed, expires_at  (UTC datetimes)
    csrf_token       per-session CSRF token (lazy-initialized)
    schema_version   2
"""

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from dashboard import db
from dashboard.config import (
    DASHBOARD_CLIENT_ID,
    DASHBOARD_CLIENT_SECRET,
    DISCORD_API_BASE,
    SESSION_MAX_AGE_DAYS,
)

logger = logging.getLogger(__name__)

SESSION_SCHEMA_VERSION = 2

# Sliding expiry is written at most once per this many seconds per session (2026-12-05, the
# same interval and rule as the main site's SESSION_TOUCH_INTERVAL_SECONDS). Every signed-in
# request used to write the shared session; a page and its follow-up calls now share one
# write. Each write sets the expiry this much PAST the lifetime, so a session still never ends
# sooner than SESSION_MAX_AGE_DAYS after its latest request (see get_session). The throttle
# keeps no memory of its own: it is read off the stored expires_at.
SESSION_TOUCH_INTERVAL_SECONDS = 300

# How long a session's cached guild list is trusted before a transparent refresh.
GUILDS_REFRESH_TTL_SECONDS = 300

# How long one process's claim on a session's guild refresh holds (2026-12-05, the same
# lease the main site uses). The claim makes the snapshot look fresh to every other
# dashboard process and the main site for this long; a process that dies mid-refresh is
# retried once it lapses, like the 60 s back-off after a failed refresh.
GUILDS_REFRESH_LEASE_SECONDS = 60

_TOKEN_URL = f"{DISCORD_API_BASE}/oauth2/token"
_HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

# Total bound on each Discord call in the guild refresh (2026-12-05, the main site uses the
# same 15 s). ``_HTTP_TIMEOUT`` is per phase (connect, each read, ...), so on its own a slow
# answer could keep one call going indefinitely. A refresh makes at most two calls, so with
# this bound it always finishes well inside its own GUILDS_REFRESH_LEASE_SECONDS claim and no
# other process can claim the same session while it is still running. A call that runs out
# counts as a failed call and takes the usual back-off.
DISCORD_CALL_TOTAL_SECONDS = 15

# Single-flight locks per session token so concurrent requests don't stampede
# Discord. Bounded LRU: a token seen once would otherwise leave a Lock in memory
# for the process lifetime. Evicting an *idle* lock is safe -- a lock only needs
# to exist for the brief refresh window; worst case after eviction is a rare
# duplicate refresh (the pre-lock behavior).
_MAX_REFRESH_LOCKS = 2048
_refresh_locks: "OrderedDict[str, asyncio.Lock]" = OrderedDict()

# refresh_guilds_now (2026-12-20): a member coming back from an invite or grant tab asks
# for their own server list at once, so a server they only just created, or only just got
# Manage Server on, shows without waiting out GUILDS_REFRESH_TTL_SECONDS. At most one such
# Discord call per session per this many seconds in this process (token -> monotonic time
# of the last one; bounded, oldest dropped first, like the locks above).
GUILDS_REFRESH_NOW_MIN_SECONDS = 15
_MAX_REFRESH_NOW_ENTRIES = 2048
_refresh_now_at: "OrderedDict[str, float]" = OrderedDict()


def _get_refresh_lock(token: str) -> asyncio.Lock:
    """Return this token's single-flight lock, creating it on first use and
    evicting the oldest idle locks once over the cap."""
    lock = _refresh_locks.get(token)
    if lock is None:
        lock = asyncio.Lock()
        _refresh_locks[token] = lock
    else:
        _refresh_locks.move_to_end(token)
    # Evict oldest-idle locks when over the cap. Never evict a held lock.
    while len(_refresh_locks) > _MAX_REFRESH_LOCKS:
        old_token, old_lock = next(iter(_refresh_locks.items()))
        if old_lock.locked():
            _refresh_locks.move_to_end(old_token)
            break
        _refresh_locks.pop(old_token, None)
    return lock


async def create_session(
    user_data: dict,
    guilds: list[dict],
    access_token: str | None = None,
    refresh_token: str | None = None,
    expires_in: int | None = None,
) -> str:
    token = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    token_expires_at = now + timedelta(seconds=int(expires_in)) if expires_in else None
    doc = {
        "token": token,
        "user_id": user_data["id"],
        "user_data": user_data,
        "guilds": guilds,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_expires_at": token_expires_at,
        "guilds_fetched_at": now,
        "created_at": now,
        "last_accessed": now,
        "expires_at": now + timedelta(days=SESSION_MAX_AGE_DAYS),
        "schema_version": SESSION_SCHEMA_VERSION,
    }
    await db.shared_sessions().insert_one(doc)
    return token


async def get_session(token: str) -> dict[str, Any] | None:
    """Look up session, slide expiration (throttled, see below), return doc or None.

    Sliding expiration is written only when the stored expiry is less than a full lifetime
    away. A throttled write (this one or the main site's) sets it a lifetime PLUS
    SESSION_TOUCH_INTERVAL_SECONDS ahead, so that means "last written more than the interval
    ago"; an unthrottled writer's expiry (exactly a lifetime) makes the next hit write at
    once. Either way, after every hit the stored expiry is at least now + the lifetime, so
    neither the expiry check here nor the TTL index on expires_at can end a session sooner
    than SESSION_MAX_AGE_DAYS after its latest request. Writes that change real state (login,
    logout, token rotation, guild refresh, CSRF token) are separate and never throttled.
    """
    doc = await db.shared_sessions().find_one({"token": token})
    if doc is None:
        return None
    now = datetime.now(timezone.utc)
    expires_at = doc.get("expires_at", datetime.min)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < now:
        await delete_session(token)
        return None
    lifetime = timedelta(days=SESSION_MAX_AGE_DAYS)
    if expires_at < now + lifetime:
        new_expires = now + lifetime + timedelta(seconds=SESSION_TOUCH_INTERVAL_SECONDS)
        await db.shared_sessions().update_one(
            {"token": token},
            {"$set": {"last_accessed": now, "expires_at": new_expires}},
        )
        doc["last_accessed"] = now
        doc["expires_at"] = new_expires
    return doc


async def delete_session(token: str):
    await db.shared_sessions().delete_one({"token": token})
    _refresh_locks.pop(token, None)
    _refresh_now_at.pop(token, None)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _is_stale(fetched_at: datetime | None, ttl: int = GUILDS_REFRESH_TTL_SECONDS) -> bool:
    fetched_at = _as_utc(fetched_at)
    if fetched_at is None:
        return True
    return (datetime.now(timezone.utc) - fetched_at).total_seconds() >= ttl


async def _post_token_refresh(refresh_token: str):
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        return await client.post(
            _TOKEN_URL,
            data={
                "client_id": DASHBOARD_CLIENT_ID,
                "client_secret": DASHBOARD_CLIENT_SECRET,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )


async def _refresh_access_token(refresh_token: str) -> dict | None:
    """Exchange the refresh token for new tokens. ``None`` on any failure (transport error,
    no answer within DISCORD_CALL_TOTAL_SECONDS, non-200, unreadable body); the caller then
    backs off and saves nothing."""
    try:
        resp = await asyncio.wait_for(
            _post_token_refresh(refresh_token), DISCORD_CALL_TOTAL_SECONDS
        )
    except asyncio.TimeoutError:
        logger.warning("OAuth token refresh timed out after %s s", DISCORD_CALL_TOTAL_SECONDS)
        return None
    except httpx.HTTPError as e:
        logger.warning("OAuth token refresh error: %s", e)
        return None
    if resp.status_code != 200:
        logger.info("OAuth token refresh failed: %s", resp.status_code)
        return None
    try:
        payload = resp.json()
    except Exception as e:
        logger.warning("OAuth token refresh returned an unreadable body: %s", type(e).__name__)
        return None
    if not isinstance(payload, dict):
        logger.warning("OAuth token refresh returned a %s, not an object", type(payload).__name__)
        return None
    return payload


async def _get_guilds(access_token: str):
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        return await client.get(
            f"{DISCORD_API_BASE}/users/@me/guilds",
            headers={"Authorization": f"Bearer {access_token}"},
        )


async def _fetch_guild_list(access_token: str) -> tuple[bool, Any]:
    """The member's server list from Discord as ``(True, guilds)``, or ``(False, None)``
    when the call failed in ANY way: transport error, no answer within
    DISCORD_CALL_TOTAL_SECONDS, non-200, unreadable body. Shared by the stale refresh and
    ``refresh_guilds_now`` (2026-12-20), so both fail and log the same way."""
    try:
        resp = await asyncio.wait_for(
            _get_guilds(access_token), DISCORD_CALL_TOTAL_SECONDS
        )
    except Exception as e:
        logger.warning("Guild refresh error: %s: %s", type(e).__name__, e)
        return False, None

    if resp.status_code != 200:
        logger.info("Guild refresh failed: %s", resp.status_code)
        return False, None

    try:
        return True, resp.json()
    except Exception as e:
        logger.warning("Guild refresh returned an unreadable body: %s", type(e).__name__)
        return False, None


async def _backoff(token: str, session: dict, updates: dict | None = None) -> dict:
    set_doc = dict(updates or {})
    set_doc["guilds_fetched_at"] = datetime.now(timezone.utc) - timedelta(
        seconds=GUILDS_REFRESH_TTL_SECONDS - 60
    )
    await db.shared_sessions().update_one({"token": token}, {"$set": set_doc})
    session.update(set_doc)
    return session


async def _claim_guild_refresh(token: str, latest: dict) -> bool:
    """Atomically claim this session's guild refresh. True for exactly one caller.

    Discord rotates the refresh token on every use, and the session store is shared by
    every bot dashboard and the main site, so two processes refreshing the same session at
    once leave one of them holding a dead token. The in-process lock only covers one
    process; this conditional update covers all of them. It only matches while the stored
    snapshot (``guilds_fetched_at`` and ``refresh_token``) is still the one ``latest`` read,
    and it moves ``guilds_fetched_at`` so the snapshot looks fresh for
    ``GUILDS_REFRESH_LEASE_SECONDS``. Any other process then finds nothing to claim. If the
    claimant dies, the snapshot turns stale again when the lease runs out and the next
    request claims it. Same claim as the main site's ``_claim_guild_refresh``.
    """
    claimed_at = datetime.now(timezone.utc) - timedelta(
        seconds=GUILDS_REFRESH_TTL_SECONDS - GUILDS_REFRESH_LEASE_SECONDS
    )
    result = await db.shared_sessions().update_one(
        {
            "token": token,
            # The values exactly as read; None also matches a missing field.
            "guilds_fetched_at": latest.get("guilds_fetched_at"),
            "refresh_token": latest.get("refresh_token"),
        },
        {"$set": {"guilds_fetched_at": claimed_at}},
    )
    return result.matched_count > 0


async def refresh_guilds_if_stale(session: dict) -> dict:
    """Best-effort refresh of the session's cached Discord guild list.

    Only the process that claims the refresh calls Discord (see ``_claim_guild_refresh``);
    every other caller keeps the cached list. A failed refresh backs off about a minute and
    still saves a just-rotated refresh token."""
    await _refresh_guilds_if_stale(session)
    return session


async def _refresh_guilds_if_stale(session: dict) -> bool:
    """The body of ``refresh_guilds_if_stale``: updates ``session`` in place and returns
    True only when a new list was fetched from Discord and saved."""
    token = session.get("token")
    if not token or not session.get("access_token"):
        return False
    if not _is_stale(session.get("guilds_fetched_at")):
        return False

    async with _get_refresh_lock(token):
        latest = await db.shared_sessions().find_one({"token": token})
        if latest is None:
            return False
        if not _is_stale(latest.get("guilds_fetched_at")):
            session["guilds"] = latest.get("guilds", session.get("guilds"))
            session["guilds_fetched_at"] = latest.get("guilds_fetched_at")
            return False
        # One refresh per session across every process; the others keep the cached list.
        if not await _claim_guild_refresh(token, latest):
            session["guilds"] = latest.get("guilds", session.get("guilds"))
            return False

        access_token = latest.get("access_token")
        refresh_token = latest.get("refresh_token")
        token_expires_at = _as_utc(latest.get("token_expires_at"))
        updates: dict = {}

        if access_token and token_expires_at and token_expires_at <= datetime.now(timezone.utc):
            if not refresh_token:
                await _backoff(token, session)
                return False
            new_tokens = await _refresh_access_token(refresh_token)
            if not new_tokens:
                await _backoff(token, session)
                return False
            access_token = new_tokens.get("access_token", access_token)
            updates["access_token"] = access_token
            if new_tokens.get("refresh_token"):
                updates["refresh_token"] = new_tokens["refresh_token"]
            if new_tokens.get("expires_in"):
                updates["token_expires_at"] = datetime.now(timezone.utc) + timedelta(
                    seconds=int(new_tokens["expires_in"])
                )

        # A guild fetch that fails in ANY way (transport error, non-200, unreadable body)
        # backs off and still saves ``updates``: if the access token was just refreshed,
        # Discord has already spent the old refresh token, so dropping the rotated one would
        # leave the session unable to refresh ever again (2026-12-05, as the main site does).
        # Running out of DISCORD_CALL_TOTAL_SECONDS is one of those failures.
        ok, guilds = await _fetch_guild_list(access_token)
        if not ok:
            await _backoff(token, session, updates)
            return False

        updates["guilds"] = guilds
        updates["guilds_fetched_at"] = datetime.now(timezone.utc)
        await db.shared_sessions().update_one({"token": token}, {"$set": updates})
        session.update(updates)
        return True


def _adopt_stored_guilds(session: dict, latest: dict) -> None:
    """Hand the caller the list as stored now (another request may have just saved it)."""
    session["guilds"] = latest.get("guilds", session.get("guilds"))
    session["guilds_fetched_at"] = latest.get("guilds_fetched_at")


def _note_refresh_now(token: str, now: float) -> None:
    _refresh_now_at[token] = now
    _refresh_now_at.move_to_end(token)
    while len(_refresh_now_at) > _MAX_REFRESH_NOW_ENTRIES:
        _refresh_now_at.popitem(last=False)


async def refresh_guilds_now(session: dict) -> bool:
    """Refresh the member's own server list now, not when it turns stale. Added 2026-12-20
    for the return from an invite or grant tab: a server the member only just created, or
    only just got Manage Server on, is otherwise missing for up to
    GUILDS_REFRESH_TTL_SECONDS, so a bot's server list never offers it.

    Updates ``session`` in place (as ``refresh_guilds_if_stale`` does) and returns True only
    when a new list was fetched from Discord and saved. Nothing is asked of Discord when:

    - this process already asked for this session less than GUILDS_REFRESH_NOW_MIN_SECONDS
      ago (the throttle; the caller is handed the list as stored now, which covers a call
      that waited behind the one in flight);
    - the stored list is itself younger than that (someone just refreshed it).

    With a live access token this is a plain read of the member's server list: it spends no
    refresh token and writes only ``guilds`` and ``guilds_fetched_at``, so it needs no
    cross-process claim (a duplicate read in another process is harmless). A failed read
    writes nothing and keeps the cached list; the throttle spaces the next try. When the
    access token has expired the refresh token must be spent, which only the claimed stale
    refresh may do, so the call is handed to ``refresh_guilds_if_stale``'s path (fetch,
    claim, rotation and back-off all as there) and refreshes only if the list is stale.
    """
    token = session.get("token")
    if not token or not session.get("access_token"):
        return False

    async with _get_refresh_lock(token):
        latest = await db.shared_sessions().find_one({"token": token})
        if latest is None:
            return False
        now = time.monotonic()
        last = _refresh_now_at.get(token)
        if last is not None and now - last < GUILDS_REFRESH_NOW_MIN_SECONDS:
            _adopt_stored_guilds(session, latest)
            return False
        if not _is_stale(latest.get("guilds_fetched_at"), GUILDS_REFRESH_NOW_MIN_SECONDS):
            _adopt_stored_guilds(session, latest)
            return False
        _note_refresh_now(token, now)

        access_token = latest.get("access_token")
        token_expires_at = _as_utc(latest.get("token_expires_at"))
        expired = token_expires_at is not None and token_expires_at <= datetime.now(timezone.utc)
        if access_token and not expired:
            ok, guilds = await _fetch_guild_list(access_token)
            if not ok:
                return False
            updates = {"guilds": guilds, "guilds_fetched_at": datetime.now(timezone.utc)}
            await db.shared_sessions().update_one({"token": token}, {"$set": updates})
            session.update(updates)
            return True

    # Outside the lock: the stale path takes the same (non-reentrant) lock itself.
    return await _refresh_guilds_if_stale(session)


OAUTH_STATE_TTL_SECONDS = 600


async def ensure_oauth_state_ttl_index() -> None:
    """Create TTL index on WebSessions.OAuthStates.created_at (10 min)."""
    await db.oauth_states().create_index(
        "created_at",
        expireAfterSeconds=OAUTH_STATE_TTL_SECONDS,
        name="oauth_state_ttl",
    )


async def ensure_session_ttl_index() -> None:
    """Create TTL index on WebSessions.SharedSessions.expires_at so expired
    sessions are reaped from the shared store even if no bot deletes them."""
    await db.shared_sessions().create_index(
        "expires_at",
        expireAfterSeconds=0,
        name="session_expires_ttl",
    )


async def store_oauth_state(state: str, redirect_url: str) -> None:
    await db.oauth_states().insert_one({
        "state": state,
        "redirect_url": redirect_url,
        "created_at": datetime.now(timezone.utc),
    })


async def consume_oauth_state(state: str) -> str | None:
    """Atomically retrieve + delete an OAuth state. Returns redirect_url or None."""
    doc = await db.oauth_states().find_one_and_delete({"state": state})
    return doc.get("redirect_url") if doc else None
