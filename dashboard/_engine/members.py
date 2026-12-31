# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Engine routes behind the roles-and-members field (added 2026-12-29, opt-in).

A setting that names members needs two things the page cannot do on its own: find a member
by name, and say who the stored ids are (``frontend/components/settings/RolesAndMembersField.tsx``
through ``frontend/api/memberRoutes.ts``).

- ``GET /guilds/{guild_id}/members/search?q=<text>``: members whose username or nickname
  starts with the text (Discord's Search Guild Members, asked with the bot's token), at most
  ``SEARCH_RESULTS``. Answers ``{"members": [row, ...]}``. 400 for a text shorter than
  ``QUERY_MIN`` or longer than ``QUERY_MAX`` characters once trimmed, 502 when Discord could
  not be asked: an empty list always means nobody matched.
- ``GET /guilds/{guild_id}/members/names?ids=<id>,<id>``: who these ids are, at most
  ``NAMES_MAX`` (400 above it). Answers ``{"members": [row, ...], "gone": [id, ...],
  "unavailable": [id, ...]}``: every id is in exactly one of the three. ``gone`` is Discord
  saying it is no member of this server; ``unavailable`` is no answer about it, which is no
  statement about the member at all.

A row is ``{"id", "display_name", "username"}`` and nothing else; the username is there
because two members can show the same name, and because the search matches it. Nothing is
stored or cached on either side (``Cache-Control: no-store``). The text and the ids travel in
the query string, which the engine's request log leaves out, and the reader
(``discord_cache.search_members`` / ``find_members``) logs neither.

The gate is the bot's own, handed in: it takes the ``guild_id`` path parameter and refuses
anyone who may not open that server's panel. Both routes are rate limited per address.

Usage (in a bot's ``app.py``)::

    from dashboard._engine.members import make_members_router
    from dashboard.auth.panel_role import require_guild_admin

    app.include_router(make_members_router(guild_admin=require_guild_admin), prefix="/api")

A dashboard that does not include it behaves exactly as before.
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Response

from dashboard._engine.discord_cache import discord_cache
from dashboard._engine.rate_limit import rate_limit_dependency

#: A search text's length once trimmed: a single letter names nobody in particular, and no
#: Discord name is longer than 32.
QUERY_MIN, QUERY_MAX = 2, 32
SEARCH_RESULTS = 10
NAMES_MAX = 25

DISCORD_UNREACHABLE = "Discord could not be asked just now. Try again in a moment."


def make_members_router(*, guild_admin: Callable[..., Any]) -> APIRouter:
    """The two member routes, behind the bot's own panel gate."""
    router = APIRouter(tags=["members"])

    @router.get(
        "/guilds/{guild_id}/members/search",
        dependencies=[Depends(rate_limit_dependency("member_search", 40, 60))],
    )
    async def search_members(
        guild_id: str, response: Response, q: str = "", _session: Any = Depends(guild_admin),
    ) -> dict:
        response.headers["Cache-Control"] = "no-store"
        text = q.strip()
        if not QUERY_MIN <= len(text) <= QUERY_MAX:
            raise HTTPException(
                status_code=400,
                detail=f"Type between {QUERY_MIN} and {QUERY_MAX} characters of a name.",
            )
        members = await discord_cache.search_members(guild_id, text, limit=SEARCH_RESULTS)
        if members is None:
            raise HTTPException(status_code=502, detail=DISCORD_UNREACHABLE)
        return {"members": members}

    @router.get(
        "/guilds/{guild_id}/members/names",
        dependencies=[Depends(rate_limit_dependency("member_names", 40, 60))],
    )
    async def member_names(
        guild_id: str, response: Response, ids: str = "", _session: Any = Depends(guild_admin),
    ) -> dict:
        response.headers["Cache-Control"] = "no-store"
        wanted = list(dict.fromkeys(i.strip() for i in ids.split(",") if i.strip()))
        if len(wanted) > NAMES_MAX:
            raise HTTPException(status_code=400, detail=f"Ask about at most {NAMES_MAX} members at once.")
        members, gone, unavailable = await discord_cache.find_members(guild_id, wanted)
        return {"members": members, "gone": gone, "unavailable": unavailable}

    return router
