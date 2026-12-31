"""Dashboard API routes - user info, guilds, channels, roles, bot invite."""

import asyncio
import logging
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException

from dashboard import db
from dashboard._engine.discord_cache import discord_cache
from dashboard._engine.freshness import bot_guild_ids_for_session
from dashboard.auth.dependencies import (
    get_current_user,
    require_panel_access,
)
from dashboard.auth.panel_role import resolve_panel_role
from dashboard.config import BOT_TOKEN, DISCORD_API_BASE, MANAGE_GUILD_PERMISSION

logger = logging.getLogger(__name__)
router = APIRouter(tags=["dashboard"])

_CACHE_TTL = 300
_RESOURCE_CACHE_TTL = 60

_bot_id_cache: dict[str, object] = {"id": None, "ts": 0.0}
_channels_cache: dict[str, dict] = {}
_roles_cache: dict[str, dict] = {}

_ADMIN_PROBE_LIMIT = 25


@router.get("/me")
async def me(session: dict = Depends(get_current_user)):
    user = session["user_data"]
    can_manage_any = any(
        (int(g.get("permissions", 0)) & MANAGE_GUILD_PERMISSION) == MANAGE_GUILD_PERMISSION
        for g in session.get("guilds", [])
    )

    bot_guild_ids = await _fetch_bot_guild_ids()
    candidate_ids = [
        g["id"] for g in session.get("guilds", [])
        if g["id"] in bot_guild_ids
    ][:_ADMIN_PROBE_LIMIT]
    results = await asyncio.gather(
        *(resolve_panel_role(session, gid, verify_manage_live=False) for gid in candidate_ids),
        return_exceptions=True,
    )
    roles = [r for r in results if isinstance(r, str)]
    can_access_admin_any = can_manage_any or any(r == "admin" for r in roles)

    return {
        "id": user["id"],
        "username": user.get("username"),
        "global_name": user.get("global_name"),
        "avatar": user.get("avatar"),
        "discriminator": user.get("discriminator"),
        "can_manage_any": can_manage_any,
        "can_access_admin_any": can_access_admin_any,
        "can_access_settings_any": can_access_admin_any,
    }


async def _fetch_bot_guild_ids() -> set[str]:
    """The set of guild IDs the bot is currently in, from the dashboard engine's shared
    cache (``discord_cache.bot_guild_ids``, 2026-12-20).

    This route file used to keep its own 300 s copy. The engine does everything that copy
    did: an empty set without a bot token, a 300 s TTL that only reuses a non-empty list,
    paging 200 at a time, one retry after a 429 (``Retry-After``), and on a failed page the
    last good list (or what was read so far). It adds a request timeout and single-flight,
    so concurrent page loads share one Discord call. The plain readers (``/me``, the
    rules router's cross-server check, the member data view) come through here, on the
    plain 300 s cache. ``GET /guilds`` reads a fresher list through the dashboard
    engine's ``bot_guild_ids_for_session`` instead (2026-12-24).
    """
    return await discord_cache.bot_guild_ids()


async def _guild_ids_with_config(guild_ids: list[str]) -> set[str]:
    """Return the subset of guild_ids that have a guild_settings document."""
    if not guild_ids:
        return set()
    cursor = db.guild_settings().find(
        {"guild_id": {"$in": list(guild_ids)}},
        {"guild_id": 1},
    )
    return {doc["guild_id"] async for doc in cursor}


@router.get("/guilds")
async def guilds(session: dict = Depends(get_current_user), prefer: str | None = None):
    session_guilds = session.get("guilds", [])
    if not session_guilds:
        return []

    candidate_ids = [g["id"] for g in session_guilds]
    # The bot's server list is never more than about 15 s old, so a server the bot was
    # removed from stops reading "bot present" within that; a server the user manages
    # that the list lacks may be one they have just invited it to, so the engine asks
    # Discord about each such server directly (at most five per call, the
    # longest-unasked first, each answer kept 10 s). ``prefer`` (optional) is a server
    # to ask about first; it only orders the managed servers. The answer is used for
    # the whole response (the dashboard engine's ``bot_guild_ids_for_session``, as
    # TheCodex and TheHost, 2026-12-24).
    bot_guild_ids, configured_ids = await asyncio.gather(
        bot_guild_ids_for_session(session_guilds, prefer),
        _guild_ids_with_config(candidate_ids),
    )

    probe_targets = [gid for gid in candidate_ids if gid in bot_guild_ids]
    role_results = await asyncio.gather(
        *(resolve_panel_role(session, gid, verify_manage_live=False) for gid in probe_targets),
        return_exceptions=True,
    )
    panel_roles = {
        gid: (r if isinstance(r, str) else "none")
        for gid, r in zip(probe_targets, role_results)
    }

    out: list[dict] = []
    for guild in session_guilds:
        gid = guild["id"]
        perms = int(guild.get("permissions", 0))
        has_manage = (perms & MANAGE_GUILD_PERMISSION) == MANAGE_GUILD_PERMISSION
        panel_role = panel_roles.get(gid, "none")
        in_bot_guild = gid in bot_guild_ids
        # Members are kept, with panel_role "none" - the dashboard home now has a member
        # pane (which routes carry your messages), so dropping them left an ordinary
        # member with an empty page. They are only kept where the bot is actually
        # present; a server relay is not in has nothing to tell a member. Callers that
        # are admin-only, like the settings web scene, filter on panel_role themselves.
        if not has_manage and panel_role == "none" and not in_bot_guild:
            continue
        out.append({
            "id": gid,
            "name": guild["name"],
            "icon": guild.get("icon"),
            "bot_in_guild": in_bot_guild,
            "has_config": gid in configured_ids,
            "setup_required": not in_bot_guild,
            "panel_role": panel_role if panel_role != "none" else (
                "admin" if has_manage else "none"
            ),
        })
    return out


@router.get("/bot-invite-url")
async def bot_invite_url():
    if not BOT_TOKEN:
        return {"url": None}
    now = time.monotonic()
    if _bot_id_cache["id"] and now - _bot_id_cache["ts"] < _CACHE_TTL:
        bot_id = _bot_id_cache["id"]
    else:
        async with httpx.AsyncClient() as client:
            headers = {"Authorization": f"Bot {BOT_TOKEN}"}
            resp = await client.get(f"{DISCORD_API_BASE}/users/@me", headers=headers)
            if resp.status_code != 200:
                return {"url": None}
            bot_id = resp.json()["id"]
            _bot_id_cache["id"] = bot_id
            _bot_id_cache["ts"] = now

    # Bare install link: scopes and the permission set come from the app's Default
    # Install Settings in the Discord Developer Portal, so the portal is the one place
    # they are set and nothing here can drift from it. Portal set (verified 2026-09-26):
    # 117760 - View Channel, Send Messages, Embed Links, Attach Files,
    # Read Message History.
    url = f"https://discord.com/oauth2/authorize?client_id={bot_id}"
    return {"url": url}


def forget_listings(guild_id: str) -> None:
    """Drop one server's cached channel and role lists, so a channel or role just created here
    is in the next one. The engine's own cache is dropped by the create itself."""
    _channels_cache.pop(guild_id, None)
    _roles_cache.pop(guild_id, None)


async def fetch_guild_channels(guild_id: str) -> list[dict]:
    """The guild's channel listing, from the shared 60-second cache.

    Extracted from ``guild_channels`` unchanged so a route that must NOT be gated on
    panel access (the member relay view) can resolve channel NAMES server-side without
    re-implementing the fetch, the 429 retry or the cache. It carries no authorization of
    its own - every caller does its own gating first, and a member-facing caller must
    return names only, never the whole listing.
    """
    now = time.monotonic()
    cached = _channels_cache.get(guild_id)
    if cached and now - cached["ts"] < _RESOURCE_CACHE_TTL:
        return cached["data"]

    headers = {"Authorization": f"Bot {BOT_TOKEN}"}
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}/channels", headers=headers)
        if resp.status_code == 429:
            await asyncio.sleep(float(resp.headers.get("Retry-After", "2")))
            resp = await client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}/channels", headers=headers)
        if resp.status_code != 200:
            logger.warning("Failed to fetch channels for %s: %s", guild_id, resp.status_code)
            return []

    raw = resp.json()
    channels = [
        {"id": c["id"], "name": c["name"], "type": c["type"], "parent_id": c.get("parent_id"),
         "position": c.get("position", 0)}
        for c in raw if c["type"] in (0, 4, 5)
    ]
    channels.sort(key=lambda c: (c["type"] != 4, c["position"]))
    _channels_cache[guild_id] = {"data": channels, "ts": now}
    return channels


@router.get("/guilds/{guild_id}/channels")
async def guild_channels(guild_id: str, session: dict = Depends(get_current_user)):
    await require_panel_access(session, guild_id)
    return await fetch_guild_channels(guild_id)


@router.get("/guilds/{guild_id}/roles")
async def guild_roles(guild_id: str, session: dict = Depends(get_current_user)):
    await require_panel_access(session, guild_id)
    now = time.monotonic()
    cached = _roles_cache.get(guild_id)
    if cached and now - cached["ts"] < _RESOURCE_CACHE_TTL:
        return cached["data"]

    headers = {"Authorization": f"Bot {BOT_TOKEN}"}
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}/roles", headers=headers)
        if resp.status_code == 429:
            await asyncio.sleep(float(resp.headers.get("Retry-After", "2")))
            resp = await client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}/roles", headers=headers)
        if resp.status_code != 200:
            return []

    roles = [
        {"id": r["id"], "name": r["name"], "color": r.get("color", 0), "position": r.get("position", 0)}
        for r in resp.json()
        if r.get("position", 0) > 0 and not r.get("managed", False)
    ]
    roles.sort(key=lambda r: -r["position"])
    _roles_cache[guild_id] = {"data": roles, "ts": now}
    return roles
