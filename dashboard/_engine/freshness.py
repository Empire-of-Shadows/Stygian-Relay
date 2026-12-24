# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Engine routes for the invite and grant watchers (added 2026-12-20, opt-in).

After an admin opens an invite or a "Grant permissions" link in a new tab, the page
watches for the change (``frontend/hooks/useWatchUntil.ts``). Two things the page cannot
do on its own need a route:

- ``POST /session/refresh-guilds`` refreshes the member's own server list now
  (``auth.session.refresh_guilds_now``, at most one Discord call per session per 15 s),
  so a server they only just created, or only just got Manage Server on, can appear.
  Answers ``{"refreshed": bool}``.
- ``POST /guilds/{guild_id}/forget-cache`` drops that server's cached channels, roles
  and the bot's member record (``discord_cache.forget_guild``, at most once per server
  per 10 s), so a permission just granted reads as held. Answers ``{"forgotten": bool}``.

The auth dependencies are the bot's own, handed in, because each bot keeps its session
and panel-access rules in its seam. Both routes are POSTs, so the dashboard's CSRF
middleware covers them like any other mutating request. Neither answer carries anything
but the one flag.

Usage (in a bot's ``app.py``)::

    from dashboard._engine.freshness import make_freshness_router
    from dashboard.auth.dependencies import get_current_user
    from dashboard.auth.panel_role import require_guild_admin_for_write

    app.include_router(
        make_freshness_router(
            current_user=get_current_user,
            guild_admin=require_guild_admin_for_write,
        ),
        prefix="/api",
    )

A dashboard that does not include it behaves exactly as before.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends

from dashboard._engine.auth.panel_access import managed_guild_ids
from dashboard._engine.auth.session import refresh_guilds_now
from dashboard._engine.discord_cache import discord_cache


async def bot_guild_ids_for_session(session_guilds: list, prefer: Optional[str] = None) -> set:
    """The servers the bot is in, for a ``GET /guilds`` (2026-12-22, round D2a: TheCodex's
    and TheHost's copies moved here; all six bots since 2026-12-24): the bot's server list
    plus each server the member manages (``managed_guild_ids``) that Discord confirms the
    bot is in (``discord_cache.bot_guild_ids_with``). The list is never more than about
    15 s old (2026-12-24; it was up to 300 s), so a server the bot was removed from stops
    reading "bot present" within that; a server just invited to can still be missing from
    it, so each managed server it lacks is asked about directly (at most five per call,
    the longest-unasked first, each answer kept 10 s). ``prefer`` is the server an invite
    watcher waits on, asked first; it only orders the managed servers and is never asked
    otherwise."""
    return await discord_cache.bot_guild_ids_with(
        managed_guild_ids(session_guilds), prefer=(prefer,) if prefer else (),
    )


def make_freshness_router(
    *,
    current_user: Callable[..., Any],
    guild_admin: Callable[..., Any],
) -> APIRouter:
    """The two watcher routes, gated by the bot's own dependencies.

    ``current_user`` resolves the signed-in session (401 otherwise); ``guild_admin``
    takes the ``guild_id`` path parameter and refuses anyone who is not an admin of
    that server (403)."""
    router = APIRouter(tags=["freshness"])

    @router.post("/session/refresh-guilds")
    async def refresh_session_guilds(session: dict = Depends(current_user)) -> dict:
        return {"refreshed": bool(await refresh_guilds_now(session))}

    @router.post("/guilds/{guild_id}/forget-cache")
    async def forget_guild_cache(
        guild_id: str,
        _session: dict = Depends(guild_admin),
    ) -> dict:
        return {"forgotten": bool(discord_cache.forget_guild(guild_id))}

    return router
