"""Create a role or a text channel from the dashboard (2026-12-30, after TheCodex and
ImperialReminder).

The dashboard half of the admin panel's Create buttons. The rules (which permission the bot
needs, name rules, Discord's limits) live in the engine, ``dashboard/_engine/discord_objects.py``.

Same access as saving settings: a panel admin, asked of Discord fresh. Creating saves nothing;
the page selects the new role or channel and the person saves as usual. Every create is recorded
in the change history. A role is never made mentionable: the bot pings none.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dashboard._engine import discord_objects as objects
from dashboard._engine.rate_limit import rate_limit_dependency
from dashboard.auth.dependencies import get_current_user, require_panel_access
from dashboard.config import BOT_TOKEN
from dashboard.routers.dashboard import forget_listings
from dashboard.services import audit

router = APIRouter(tags=["discord-objects"])

# Per IP. Creating is a deliberate click; this only stops a stuck button or a script from
# filling a server with channels.
_create_limit = rate_limit_dependency("discord_create", 10, 60)


class RoleCreate(BaseModel):
    name: str = Field(..., max_length=200)


class ChannelCreate(BaseModel):
    name: str = Field(..., max_length=200)
    kind: Literal["text"] = "text"
    parent_id: str | None = Field(default=None, max_length=32)


def _need_token() -> None:
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Bot token not configured")


def _reason(session: dict) -> str:
    return f"Dashboard: created by {audit.actor_of(session)[1]}"


async def _created(session: dict, guild_id: str, action: str, made: dict) -> dict:
    forget_listings(guild_id)
    await audit.record(session, category="settings", guild_id=guild_id, action=action,
                       payload={"name": made["name"], "id": made["id"]})
    return made


@router.get("/guilds/{guild_id}/create-abilities")
async def create_abilities(guild_id: str, session: dict = Depends(get_current_user)):
    """What the bot may create in this server, for the Create buttons."""
    await require_panel_access(session, guild_id)
    _need_token()
    return await objects.create_abilities(str(guild_id))


@router.post("/guilds/{guild_id}/roles", status_code=201, dependencies=[Depends(_create_limit)])
async def create_role(guild_id: str, body: RoleCreate, session: dict = Depends(get_current_user)):
    await require_panel_access(session, guild_id, fresh=True)
    _need_token()
    try:
        role = await objects.create_role(str(guild_id), body.name, reason=_reason(session))
    except objects.CreateRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    return await _created(session, str(guild_id), "create_role", role)


@router.post("/guilds/{guild_id}/channels", status_code=201, dependencies=[Depends(_create_limit)])
async def create_channel(guild_id: str, body: ChannelCreate,
                         session: dict = Depends(get_current_user)):
    await require_panel_access(session, guild_id, fresh=True)
    _need_token()
    try:
        channel = await objects.create_channel(
            str(guild_id), body.name, kind=body.kind, parent_id=body.parent_id or None,
            reason=_reason(session),
        )
    except objects.CreateRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    return await _created(session, str(guild_id), "create_channel", channel)
