"""User-scoped API: the member's own privacy choices, export, erasure, and relay view.

Every route here is gated on ``get_current_user`` ONLY - never ``require_panel_access``.
That is the point of the file: these are a member's own data and a member's own view of
where their messages go, and an ordinary member with no permissions in any server must be
able to reach all of it. Guild-scoped routes additionally check that the caller is a
member of the guild they named, from the session's guild snapshot.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from dashboard.auth.dependencies import get_current_user
# Private-by-name but same-package: the bot's guild-id set is fetched and cached once in
# the dashboard router, and a second copy here would double the Discord calls.
from dashboard.routers.dashboard import _fetch_bot_guild_ids
from dashboard.services import relay_view, user_data

router = APIRouter(tags=["user-data"])


async def _resolve_scope(session: dict, guild_id: str | None) -> str | None:
    """Validate an optional guild_id: a server the member is in, or one that still holds
    something of theirs (the scope picker lists those too). Returns str or None."""
    if not guild_id:
        return None
    if not str(guild_id).isdigit():
        raise HTTPException(status_code=400, detail="Invalid guild_id")
    member = any(str(g.get("id")) == str(guild_id) for g in session.get("guilds", []))
    if not member and str(guild_id) not in await user_data.distinct_guild_ids(
        str(session["user_data"]["id"])
    ):
        raise HTTPException(
            status_code=404,
            detail="You are not a member of this server (or your session is out of date).",
        )
    return str(guild_id)


# ── Privacy choices ──────────────────────────────────────────────────────────


#: A Discord snowflake as text: ASCII digits only (``str.isdigit`` also accepts other
#: scripts' digits, which no guild id contains).
_SNOWFLAKE = re.compile(r"[0-9]{1,20}")


def _privacy_payload(session: dict, choices: dict) -> dict:
    """The GET/PUT answer: account-wide choices plus one entry per server with its own.

    Server names come from the session's guild list (no Discord call); a server the
    member is no longer in reports a null name and the page shows the id.
    """
    names = {str(g.get("id")): g.get("name") for g in session.get("guilds", [])}
    servers = [
        {"id": gid, "name": names.get(gid), "features": flags}
        for gid, flags in choices["guilds"].items()
    ]
    servers.sort(key=lambda s: (s["name"] is None, (s["name"] or "").casefold(), s["id"]))
    return {"features": choices["features"], "servers": servers}


def _toggle_changes(raw: Any, where: str) -> dict[str, bool]:
    """One map of toggle changes: known toggle names only, true/false values only.

    A ``True`` value means OPTED OUT of that thing, matching the bot-side flag polarity
    in ``storage/settings/user_preferences.py``.
    """
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail=f"{where} must be an object of toggles.")
    for name, value in raw.items():
        if name not in user_data.PRIVACY_FEATURES:
            raise HTTPException(status_code=400, detail=f"Unknown privacy toggle: {name}")
        if not isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"{name} must be true or false.")
    return dict(raw)


@router.get("/user/privacy", summary="The signed-in member's relay privacy choices")
async def get_privacy(session: dict = Depends(get_current_user)):
    """Read the member's privacy choices.

    ``features`` holds the account-wide choices; ``servers`` lists each server the
    member made choices for with ``/privacy`` in Discord (``id``, ``name``,
    ``features``). Everything defaults to false when nothing has ever been saved, so a
    first visit returns a complete answer rather than a 404.
    """
    user_id = str(session["user_data"]["id"])
    return _privacy_payload(session, await user_data.get_privacy_choices(user_id))


@router.put("/user/privacy", summary="Save the signed-in member's relay privacy choices")
async def put_privacy(
    body: Any = Body(None),
    session: dict = Depends(get_current_user),
):
    """Save the choices the member changed and return everything as stored afterwards.

    The body names only what changed: ``{"features": {toggle: bool}, "servers":
    {guild id: {toggle: bool}}}``, either part optional, at least one toggle in all.
    Each toggle is written as its own key, so a change made with ``/privacy`` in
    Discord while the page was open is kept. Anything else is a 400: an unknown field
    or toggle, a value that is not true/false, a guild id that is not digits, or a
    server the member is neither in (per the session) nor already has choices for.
    The member is always the session's; nothing in the body can name another.

    Forward-only: the choices apply in every server relay runs in (or in that one
    server), and they never delete anything. The bot picks them up within about a
    minute. Use DELETE /user/data for erasure.
    """
    user_id = str(session["user_data"]["id"])
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Send the changed toggles as an object.")
    unknown = sorted(set(body) - {"features", "servers"})
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown field: {unknown[0]}")
    features = _toggle_changes(body.get("features", {}), "features")
    raw_servers = body.get("servers", {})
    if not isinstance(raw_servers, dict):
        raise HTTPException(status_code=400, detail="servers must be an object keyed by server id.")
    servers: dict[str, dict[str, bool]] = {}
    if raw_servers:
        member_of = {str(g.get("id")) for g in session.get("guilds", [])}
        # A server already holding choices stays editable after the member left it, so
        # a choice made there can still be turned off; it only ever touches their own.
        stored = set((await user_data.get_privacy_choices(user_id))["guilds"])
        for gid, raw in raw_servers.items():
            if not _SNOWFLAKE.fullmatch(gid):
                raise HTTPException(status_code=400, detail="Invalid server id.")
            if gid not in member_of and gid not in stored:
                raise HTTPException(
                    status_code=400,
                    detail="You are not a member of that server (or your session is out of date).",
                )
            servers[gid] = _toggle_changes(raw, f"servers.{gid}")
    if not features and not any(servers.values()):
        raise HTTPException(status_code=400, detail="Nothing to save.")
    servers = {gid: changes for gid, changes in servers.items() if changes}
    choices = await user_data.set_privacy(user_id, features, servers)
    return _privacy_payload(session, choices)


# ── Scope, export, delete ────────────────────────────────────────────────────


@router.get("/user/data/guilds", summary="Servers where relay holds something of yours")
async def user_data_guilds(session: dict = Depends(get_current_user)):
    """Servers relay holds member data for, for the privacy page's scope picker."""
    user_id = str(session["user_data"]["id"])
    ids = await user_data.distinct_guild_ids(user_id)
    name_map = {str(g["id"]): g for g in session.get("guilds", [])}
    return [
        {
            "id": gid,
            "name": name_map.get(gid, {}).get("name"),
            "icon": name_map.get(gid, {}).get("icon"),
        }
        for gid in sorted(ids)
    ]


@router.get("/user/data/export", summary="Download everything relay stores about you")
async def export_data(
    guild_id: str | None = Query(None),
    session: dict = Depends(get_current_user),
):
    """Download the member's relay data as a JSON attachment, optionally one server only.

    Deliberately small: relay stores almost nothing about an individual. The file holds
    the audit entries where the member was the actor, the rules whose author filters name
    them, their premium entitlement rows, and their own privacy choices - and a ``notes``
    block explaining why there is nothing else, so the download is not mistaken for a
    broken export.
    """
    user_id = str(session["user_data"]["id"])
    gid = await _resolve_scope(session, guild_id)
    payload = await user_data.export_all(user_id, gid)
    body = json.dumps(payload, indent=2, default=str).encode("utf-8")

    suffix = f"-server-{gid}" if gid is not None else ""
    filename = f"stygian-relay-data-{user_id}{suffix}.json"
    return StreamingResponse(
        iter([body]),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class DeleteRequest(BaseModel):
    confirm: bool = False
    guild_id: str | None = None


@router.delete("/user/data", summary="Erase your data from relay's rules")
async def delete_data(
    body: DeleteRequest,
    session: dict = Depends(get_current_user),
):
    """Erase the member's id from relay's forwarding rules, optionally one server only.

    Must be confirmed by sending ``{confirm: true}``.

    Full erasure (owner ruling 2026-08-13): the member's id is removed from every rule's
    allow and deny author-filter lists in scope. This CHANGES WHAT THE SERVER RELAYS - a
    deny entry that was keeping their messages out goes with it, as does an allow entry
    that was the only thing letting them through.

    Kept on purpose: audit entries (a server keeps a complete record of who changed
    what), the member's privacy choices (an erasure must never switch relaying back on),
    and premium entitlements (a purchase record). Copies already posted into a Discord
    channel cannot be deleted by relay at all.
    """
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Delete must be confirmed by sending {confirm: true}.",
        )
    user_id = str(session["user_data"]["id"])
    gid = await _resolve_scope(session, body.guild_id)
    deleted = await user_data.delete_all(user_id, gid)
    return {"user_id": user_id, "guild_id": gid, "deleted": deleted}


# ── The member's relay view ──────────────────────────────────────────────────


@router.get("/user/relay-view", summary="Where your messages go, per server")
async def relay_view_endpoint(
    guild: str | None = Query(None),
    session: dict = Depends(get_current_user),
):
    """Active routes in the member's servers, and which of them carry their messages.

    Gated on session membership rather than panel access, on purpose: this is a member's
    own answer to "where do my messages go", and it returns only what a member is
    entitled to - active routes, channel names resolved server-side, the destination
    server's name when a route leaves, and a yes/no about the caller themselves. It never
    returns the channel listing, the filter lists, or anything about another member.
    """
    user_id = str(session["user_data"]["id"])
    session_guilds = session.get("guilds", [])
    names = {str(g["id"]): g.get("name") for g in session_guilds}

    if guild is not None:
        gid = await _resolve_scope(session, guild)
        candidates = [gid] if gid else []
    else:
        candidates = [str(g["id"]) for g in session_guilds]

    bot_guild_ids = await _fetch_bot_guild_ids()
    shared = [gid for gid in candidates if gid in bot_guild_ids]

    return await relay_view.build_member_view(user_id, shared, names)
