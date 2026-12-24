"""The staff dashboard: permissions, headline counts, server list, and feature usage
(owner ruling 2026-12-06).

Who may call what:

- ``GET /staff/me`` - a signed-in session holding some fleet staff permission; returns the
  staff permissions that person holds (anyone holding none gets the unknown-address answer
  below, which the page reads as no permissions).
- ``GET /staff/summary`` - any signed-in session holding AT LEAST ONE ``relay.*`` staff
  permission. The server and member counts, and the responsibilities (``items``) this
  person holds, and only those.
- ``GET /staff/servers`` and ``GET /staff/usage`` - only ``relay.stats``. Server-level
  figures across every server: names, icons, member counts, and how often each command and
  button was used. Nothing about any individual member is stored in the collections these
  read, and nothing about one is returned.

Everyone else, signed in or signed out, gets exactly what an address the dashboard does not
serve gets (the vendored ``_engine/hidden_routes.py``, owner ruling 2026-12-23): a 404 for
GET, a 405 for any other method. ``/staff/me`` answers only a session holding some fleet
staff permission; anyone else gets that same answer there. So a session that is not such
a staff member learns nothing, not even that the routes exist. The
permission check is the vendored ``_engine/auth/staff.py``, which fails closed and reads the
registry on every request.

These are GETs only, so there is no CSRF dependency here. A read the figures depend on
failing answers 503 with a plain sentence, never exception text.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from dashboard._engine.auth.staff import has_staff_permission, staff_permissions
from dashboard._engine.hidden_routes import hidden_session, unknown_address
from dashboard.auth.dependencies import get_current_user
from dashboard.services import staff as staff_service
from storage.log import get_logger

logger = get_logger("dashboard.routers.staff")
router = APIRouter(tags=["staff"])

#: The session dependency of every route here: a signed-out visitor gets the answer of an
#: address the dashboard does not serve, never a 401 that would show the route exists.
_hidden_session = hidden_session(get_current_user)
_UNAVAILABLE = "These figures could not be read right now. Try again in a minute."
_BAD_DAYS = "Pick 7, 30 or 90 days."
_BAD_GUILD = "That is not a server id."
_BAD_FEATURE = "That is not a valid feature name."


def _ascii_digits(text: str) -> bool:
    """True for a non-empty run of 0-9 only."""
    return text.isascii() and text.isdigit()


async def require_relay_staff(request: Request,
                              session: dict = Depends(_hidden_session)) -> frozenset[str]:
    """FastAPI dependency: the session's Relay staff permissions; when it has none, the
    answer of an address the dashboard does not serve (a 404 for GET)."""
    permissions = staff_service.relay_permissions(await staff_permissions(session))
    if not permissions:
        raise unknown_address(request)
    return permissions


async def require_staff_stats(request: Request,
                              session: dict = Depends(_hidden_session)) -> dict:
    """FastAPI dependency: the session's user holds ``relay.stats``, else the answer of an
    address the dashboard does not serve (a 404 for GET)."""
    if not await has_staff_permission(session, staff_service.STATS_PERMISSION):
        raise unknown_address(request)
    return session


@router.get("/staff/me")
async def my_staff_permissions(request: Request,
                               session: dict = Depends(_hidden_session)):
    """The fleet staff permissions the signed-in user holds. A session holding none gets
    the answer of an address the dashboard does not serve, as the main site answers its
    staff area (owner ruling 2026-12-23); the page reads any failure here as no
    permissions."""
    permissions = sorted(await staff_permissions(session))
    if not permissions:
        raise unknown_address(request)
    return {"permissions": permissions}


@router.get("/staff/summary")
async def staff_summary(permissions: frozenset[str] = Depends(require_relay_staff)):
    """Server and member counts, then the responsibilities this staff member holds."""
    return await staff_service.summary_answer(permissions)


@router.get("/staff/servers")
async def staff_servers(_session: dict = Depends(require_staff_stats)):
    """Every server the bot is in, with its size and its 30-day use."""
    try:
        return await staff_service.servers_answer()
    except staff_service.StatsUnavailable:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)


@router.get("/staff/usage")
async def staff_usage(
    days: str = Query("30"),
    guild_id: str | None = Query(None),
    feature: str | None = Query(None),
    _session: dict = Depends(require_staff_stats),
):
    """How often each feature, command and button was used over 7, 30 or 90 days,
    everywhere or narrowed to one server (``guild_id``) and/or one ``feature``."""
    # ASCII digits only: str.isdigit() also accepts "²" and other scripts' digits, which
    # int() then refuses (a 500), or turns into a different number.
    if not _ascii_digits(days) or int(days) not in staff_service.USAGE_WINDOWS:
        raise HTTPException(status_code=400, detail=_BAD_DAYS)
    if guild_id is not None and not (_ascii_digits(guild_id) and len(guild_id) <= 25):
        raise HTTPException(status_code=400, detail=_BAD_GUILD)
    if feature is not None and not staff_service.FEATURE_KEY_RE.match(feature):
        raise HTTPException(status_code=400, detail=_BAD_FEATURE)
    try:
        return await staff_service.usage_answer(int(days), guild_id, feature)
    except staff_service.StatsUnavailable:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)
