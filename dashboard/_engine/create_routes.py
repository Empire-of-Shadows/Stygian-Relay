# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Engine routes behind the dashboards' Create buttons (added 2026-12-30, opt-in).

Four dashboards had written the same three routes over ``discord_objects.py``; this is the
one copy. What may be created, the names and Discord's limits stay in that module.

- ``GET /guilds/{guild_id}/create-abilities``: what the bot may create here, for the buttons.
- ``POST /guilds/{guild_id}/roles`` ``{"name"}``: 201 with the role in the picker's shape.
- ``POST /guilds/{guild_id}/channels`` ``{"name", "kind", "parent_id"}``: 201 with the channel.

Creating saves no setting: the page selects the new role or channel and the person saves as
usual. The two creates share one limit of ``CREATES_PER_MINUTE`` per address, which only stops
a stuck button or a script from filling a server.

What a bot hands in:

- ``guild_admin`` / ``guild_admin_for_write``: its own gates, as dependencies that take the
  ``guild_id`` path parameter, refuse anyone who may not open that server's panel, and return
  the session. The write one must ask Discord now, not a cached answer, and check CSRF unless
  the app does that for every request.
- ``on_created``: async ``(session, guild_id, kind, created)`` after a create that went
  through, to record it in the change history; ``kind`` is "role", "text", "voice" or
  "category". The role or channel exists by then, so a failure here is logged by type and
  never fails the request.
- ``channel_kinds``: what this page may create, text channels only by default.
- ``mentionable_roles``: True lets the page ask for a role everyone can mention
  (``{"mentionable": true}``), for a role the bot is going to ping. Off, that field is ignored.

Usage (in a bot's router file)::

    router = make_create_router(guild_admin=panel_reader, guild_admin_for_write=panel_writer,
                                on_created=_created)

A dashboard that does not include it behaves exactly as before.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Iterable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dashboard._engine import discord_objects as objects
from dashboard._engine.discord_cache import _is_snowflake, _token
from dashboard._engine.rate_limit import rate_limit_dependency

logger = logging.getLogger("dashboard.create_routes")

CREATES_PER_MINUTE = 10

#: Longer than Discord allows, so a slightly long name gets the engine's own words.
_NAME_MAX = 200
_ACTOR_MAX = 128


class RoleCreate(BaseModel):
    name: str = Field(..., max_length=_NAME_MAX)
    mentionable: bool = False


class ChannelCreate(BaseModel):
    name: str = Field(..., max_length=_NAME_MAX)
    kind: str = Field(default="text", max_length=16)
    parent_id: str | None = Field(default=None, max_length=32)


def _reason(session: dict) -> str:
    """The line in the server's own audit log: who pressed the button."""
    user = session.get("user_data") or {}
    name = (user.get("global_name") or user.get("username")
            or user.get("id") or session.get("user_id") or "unknown")
    return f"Dashboard: created by {str(name)[:_ACTOR_MAX]}"


def _ready(guild_id: str) -> None:
    if not _is_snowflake(guild_id):
        raise HTTPException(status_code=400, detail="Invalid server id")
    if not _token():
        raise HTTPException(status_code=503, detail="This dashboard has no bot token, so it cannot create anything.")


def make_create_router(
    *,
    guild_admin: Callable[..., Any],
    guild_admin_for_write: Callable[..., Any],
    on_created: Callable[[dict, str, str, dict], Awaitable[None]],
    channel_kinds: Iterable[str] = ("text",),
    mentionable_roles: bool = False,
) -> APIRouter:
    """The three routes, behind the bot's own panel gates."""
    kinds = frozenset(channel_kinds)
    unknown = kinds - set(objects.CHANNEL_KIND_TYPES)
    if unknown:
        raise ValueError(f"channel kinds nothing can create: {sorted(unknown)}")

    router = APIRouter(tags=["discord-objects"])
    limit = Depends(rate_limit_dependency("discord_create", CREATES_PER_MINUTE, 60))

    async def tell(session: dict, guild_id: str, kind: str, created: dict) -> dict:
        try:
            await on_created(session, guild_id, kind, created)
        except Exception as exc:
            logger.warning("After creating a %s in guild %s: %s", kind, guild_id, type(exc).__name__)
        return created

    @router.get("/guilds/{guild_id}/create-abilities")
    async def create_abilities(guild_id: str, _session: dict = Depends(guild_admin)) -> dict:
        _ready(guild_id)
        return await objects.create_abilities(guild_id)

    @router.post("/guilds/{guild_id}/roles", status_code=201, dependencies=[limit])
    async def create_role(
        guild_id: str, body: RoleCreate, session: dict = Depends(guild_admin_for_write),
    ) -> dict:
        _ready(guild_id)
        try:
            role = await objects.create_role(
                guild_id, body.name, reason=_reason(session),
                mentionable=mentionable_roles and body.mentionable,
            )
        except objects.CreateRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message)
        return await tell(session, guild_id, "role", role)

    @router.post("/guilds/{guild_id}/channels", status_code=201, dependencies=[limit])
    async def create_channel(
        guild_id: str, body: ChannelCreate, session: dict = Depends(guild_admin_for_write),
    ) -> dict:
        _ready(guild_id)
        if body.kind not in kinds:
            raise HTTPException(status_code=422, detail="That kind of channel cannot be created here.")
        try:
            channel = await objects.create_channel(
                guild_id, body.name, kind=body.kind, parent_id=body.parent_id or None,
                reason=_reason(session),
            )
        except objects.CreateRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message)
        return await tell(session, guild_id, body.kind, channel)

    return router
