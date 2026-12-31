"""FastAPI dependencies for authentication."""

from fastapi import Cookie, Depends, HTTPException, Request

from dashboard._engine.activity import record_actor
from dashboard._engine.auth.panel_access import PanelRole, has_manage_guild
from dashboard._engine.auth.session import get_session, refresh_guilds_if_stale
from dashboard._engine.auth.signing import unsign_token
from dashboard.auth.panel_role import resolve_panel_role
from dashboard.config import MANAGE_GUILD_PERMISSION, SESSION_COOKIE_NAME


async def get_current_user(
    request: Request,
    eos_session: str | None = Cookie(None, alias=SESSION_COOKIE_NAME),
) -> dict:
    if not eos_session:
        raise HTTPException(status_code=401, detail="Not authenticated")
    raw_token = unsign_token(eos_session)
    if raw_token is None:
        raise HTTPException(status_code=401, detail="Invalid session signature")
    session = await get_session(raw_token)
    if session is None:
        raise HTTPException(status_code=401, detail="Session expired")
    session = await refresh_guilds_if_stale(session)
    # Name the actor so the activity log records a person, not just an IP.
    record_actor(request, session)
    return session


def user_can_manage_guild(session: dict, guild_id: str) -> bool:
    """MANAGE_GUILD from the OAuth login snapshot (display hint only)."""
    for guild in session.get("guilds", []):
        if str(guild["id"]) == str(guild_id):
            perms = int(guild.get("permissions", 0))
            return (perms & MANAGE_GUILD_PERMISSION) == MANAGE_GUILD_PERMISSION
    return False


async def require_guild_access(session: dict, guild_id: str):
    """Require live MANAGE_GUILD for this guild."""
    if not await has_manage_guild(session, guild_id):
        raise HTTPException(status_code=403, detail="No MANAGE_GUILD permission for this guild")


async def require_panel_access(session: dict, guild_id: str, *, fresh: bool = False) -> PanelRole:
    """Resolve and require Admin tier panel access for this guild.

    The dashboard is admin-only - returns "admin" or raises 403.

    The write gate is this with ``fresh=True`` (2026-12-20): every route that CHANGES
    something calls ``require_panel_access(session, guild_id, fresh=True)`` inline, which
    asks Discord now instead of the engine's answer of up to a minute ago, so access
    taken away is gone for the very next save. Read routes keep the cached default.
    Never used as a ``Depends`` dependency: FastAPI would turn ``fresh`` into a query
    parameter the browser could set.
    """
    role = await resolve_panel_role(session, guild_id, fresh=fresh)
    if role == "none":
        raise HTTPException(status_code=403, detail="No panel access for this guild")
    return role


async def panel_reader(guild_id: str, session: dict = Depends(get_current_user)) -> dict:
    """The READ gate as a dependency, for a route the dashboard engine mounts
    (``make_permission_router``): admins of the ``guild_id`` in the path only. It takes no
    ``fresh``, so nothing can be set from the browser."""
    await require_panel_access(session, guild_id)
    return session


async def panel_writer(guild_id: str, session: dict = Depends(get_current_user)) -> dict:
    """The WRITE gate as a dependency, for a route the dashboard engine mounts
    (``make_create_router``): as ``panel_reader``, but Discord is asked now. CSRF is the app's
    middleware, before any route."""
    await require_panel_access(session, guild_id, fresh=True)
    return session
