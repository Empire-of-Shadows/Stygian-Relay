# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""Fleet staff permissions (owner ruling 2026-12-06).

Staff are trusted people who help run the bots across servers. They get NO blanket access
to any server's data: each staff item is named by one permission string (the first is
``decree.claims``, The Decree's flagged quote claims), a staff member holds only the
permissions listed on their own record, and a dashboard route serves a staff item only to a
session whose user holds that item's permission. Being a server's admin is a different
thing and is decided by the dashboard's own ``auth/panel_role.py``.

The registry is one collection shared by the whole fleet, beside the shared sessions
(``WebSessions.Staff``), written ONLY by the main site's owner-only staff page
(``Website/EmpiresWeb``). One document per staff member::

    user_id       Discord user id (STRING, unique)
    permissions   list of permission strings
    name          display name when added (a label for the owner's page, never trusted)
    added_by, added_at, updated_at

A dashboard opts in by giving its ``dashboard/db.py`` a ``staff_registry()`` accessor that
returns that collection. A dashboard without it has no staff.

Everything here FAILS CLOSED: no accessor, a record that is missing or malformed, or a read
that fails all mean "no permissions". The registry is read on every check, with no cache,
so removing someone on the main site takes effect on their next request.
"""

import logging
from typing import Any

from dashboard import db

logger = logging.getLogger(__name__)

# The longest permission string and the most permissions one record may carry. A record
# outside these is treated as malformed rather than trimmed.
PERMISSION_MAX_CHARS = 64
PERMISSIONS_MAX = 64


def _session_user_id(session: dict[str, Any] | None) -> str | None:
    """The session's Discord user id as the registry stores it (a string of digits)."""
    if not isinstance(session, dict):
        return None
    user_id = session.get("user_id")
    if user_id is None and isinstance(session.get("user_data"), dict):
        user_id = session["user_data"].get("id")
    text = str(user_id) if user_id is not None else ""
    return text if text.isdigit() else None


def _clean(permissions: Any) -> frozenset[str]:
    if not isinstance(permissions, list) or len(permissions) > PERMISSIONS_MAX:
        return frozenset()
    if not all(isinstance(p, str) and 0 < len(p) <= PERMISSION_MAX_CHARS for p in permissions):
        return frozenset()
    return frozenset(permissions)


async def staff_permissions(session: dict[str, Any] | None) -> frozenset[str]:
    """The staff permissions the session's user holds; empty for anyone who is not staff."""
    user_id = _session_user_id(session)
    accessor = getattr(db, "staff_registry", None)
    if user_id is None or accessor is None:
        return frozenset()
    try:
        record = await accessor().find_one({"user_id": user_id})
    except Exception as exc:
        # Never the exception text: it can carry a connection string.
        logger.warning("Staff registry read failed (%s); treating as not staff", type(exc).__name__)
        return frozenset()
    if not isinstance(record, dict) or record.get("user_id") != user_id:
        return frozenset()
    return _clean(record.get("permissions"))


async def has_staff_permission(session: dict[str, Any] | None, permission: str) -> bool:
    """True only when the session's user holds exactly ``permission``."""
    return bool(permission) and permission in await staff_permissions(session)
