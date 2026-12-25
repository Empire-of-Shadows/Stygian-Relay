"""Premium status API (read-only; entitlement-backed).

Codes are retired: premium comes from Discord entitlements (real purchases) or the bot owner's
`/premium-admin grant`. The dashboard only reports status.
"""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends

from dashboard.auth.dependencies import get_current_user, require_panel_access
from dashboard.services.premium import get_guild_limits, get_premium_status, plan_limits

logger = logging.getLogger(__name__)
router = APIRouter(tags=["premium"])


@router.get("/plan-limits")
async def get_plan_limits():
    """Free and premium limits as the bot enforces them. Public: the login page shows
    them before anybody signs in, and they are the same for every server."""
    return await plan_limits()


@router.get("/guilds/{guild_id}/premium")
async def get_premium(guild_id: str, session: dict = Depends(get_current_user)):
    await require_panel_access(session, guild_id)
    gid = str(guild_id)

    status = await get_premium_status(gid)
    limits = await get_guild_limits(gid)

    expires_at = status.get("expires_at")
    if isinstance(expires_at, datetime):
        expires_at = expires_at.isoformat()

    return {
        "guild_id": gid,
        "tier": status["tier"],
        "tiers": status["tiers"],
        "is_premium": status["is_premium"],
        "expires_at": expires_at,
        "max_rules": limits["max_rules"],
        "daily_limit": limits["daily_limit"],
        # Premium ended: its features keep working until grace_ends_at (Unix seconds; null
        # while no end time is known yet), then the free limits apply. Nothing is switched
        # off or changed either way. run_max_rules is how many active rules forward right
        # now (null: no run-time cap), which in the grace is more than max_rules.
        "run_max_rules": limits["run_max_rules"],
        "in_grace": limits["in_grace"],
        "premium_expired": limits["premium_expired"],
        "grace_ends_at": limits["grace_ends_at"],
        "plans": await plan_limits(),
    }
