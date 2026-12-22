# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""The panel-access gates every route of a dashboard puts in front of a server's data
(round D2a, 2026-12-22, opt-in; TheCodex's and TheHost's hand-written copies moved here).

A bot's ``auth/panel_role.py`` keeps its tier POLICY (``resolve_panel_role``: Manage Server
or a stored Panel Access Role, "admin" or "none"); this builds the three gates on top of it:

- ``require_panel_access(session, guild_id, *, fresh=False)``: 403 (``NO_PANEL_ACCESS``)
  unless the member resolves to a tier, returning it. A route that WRITES passes
  ``fresh=True`` (asks Discord now instead of an answer up to a minute old; owner ruling
  2026-12-19).
- ``require_guild_admin`` / ``require_guild_admin_for_write``: FastAPI dependencies taking
  the ``guild_id`` path parameter and the session from the bot's ``current_user``; the
  cached answer for a read route, ``fresh=True`` for a write route. Both return the
  session.

Usage (a bot's ``auth/panel_role.py`` or ``auth/dependencies.py``)::

    from dashboard._engine.auth.panel_gates import make_panel_gates

    _GATES = make_panel_gates(
        resolve_panel_role=lambda *args, **kwargs: resolve_panel_role(*args, **kwargs),
        current_user=get_current_user,
    )
    require_panel_access = _GATES.require_panel_access

The resolver is called as ``resolve_panel_role(session, guild_id, fresh=...)``. Hand in a
lambda over the module's own function, as above, when that function is looked up at call
time (a test replaces it on the module).

A dashboard that imports nothing from here behaves exactly as before.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, NamedTuple, Optional

from fastapi import Depends, HTTPException

#: The 403 of ``require_panel_access``.
NO_PANEL_ACCESS = "No panel access for this guild"


class PanelGates(NamedTuple):
    """The three gates ``make_panel_gates`` builds."""

    require_panel_access: Callable[..., Awaitable[Any]]
    require_guild_admin: Callable[..., Awaitable[dict]]
    require_guild_admin_for_write: Callable[..., Awaitable[dict]]


def make_panel_gates(*, resolve_panel_role: Callable[..., Awaitable[Any]],
                     current_user: Callable[..., Any],
                     admin_denied: Optional[str] = None) -> PanelGates:
    """The bot's three panel-access gates over its own ``resolve_panel_role``.

    ``admin_denied`` sets how the two route dependencies refuse: None (the default) runs
    them through ``require_panel_access`` (403 ``NO_PANEL_ACCESS`` when the tier is
    "none"; TheHost); a text refuses anything but "admin" with that text (TheCodex's
    "Admin access required for this guild")."""

    async def require_panel_access(session: dict, guild_id: str, *, fresh: bool = False) -> Any:
        """403 unless the user has panel access. Pass ``fresh=True`` in front of a write."""
        role = await resolve_panel_role(session, guild_id, fresh=fresh)
        if role == "none":
            raise HTTPException(status_code=403, detail=NO_PANEL_ACCESS)
        return role

    async def _admin(session: dict, guild_id: str, fresh: bool) -> dict:
        if admin_denied is None:
            await require_panel_access(session, guild_id, fresh=fresh)
            return session
        role = await resolve_panel_role(session, guild_id, fresh=fresh)
        if role != "admin":
            raise HTTPException(status_code=403, detail=admin_denied)
        return session

    async def require_guild_admin(guild_id: str, session: dict = Depends(current_user)) -> dict:
        """Route dependency for a READ route taking the ``guild_id`` path parameter: the
        signed-in member must be an admin of that server, the cached answer. Returns the
        session."""
        return await _admin(session, guild_id, False)

    async def require_guild_admin_for_write(
        guild_id: str, session: dict = Depends(current_user),
    ) -> dict:
        """``require_guild_admin`` for a route that CHANGES something: the same rule,
        asked of Discord now (``fresh=True``). Returns the session."""
        return await _admin(session, guild_id, True)

    return PanelGates(require_panel_access, require_guild_admin, require_guild_admin_for_write)


__all__ = ["NO_PANEL_ACCESS", "PanelGates", "make_panel_gates"]
