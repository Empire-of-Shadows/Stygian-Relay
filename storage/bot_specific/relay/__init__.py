# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""Stygian-Relay domain layer (master-owned; vendored into relay only).

Carried over from the retired bespoke ``database/`` package. Reaches Mongo through the shared
engine ``db_manager`` (``storage/settings/collections.py`` after the seam consolidation) via its
back-compat ``get_collection`` / ``db_client`` accessors, so the proven guild / rule / premium
query logic runs unchanged on the shared engine connection.

Exposes the module-level singletons the rest of the bot imports (same names the old
``database`` package exported, so call sites only change their import path):

    from storage.bot_specific.relay import db_manager, guild_manager, audit_log
"""

import logging
from typing import Any, Dict

from ...error_text import describe_error, traceback_for
from ...settings.collections import db_manager
from ...premium import PremiumManager, PremiumState, SCOPE_GUILD
from .guild.guild_manager import GuildManager
from .audit import AuditLog
from .exceptions import DatabaseConnectionError, DatabaseOperationError

# Domain managers over the shared engine db_manager (constructed at import; the engine is
# initialized later by Relay.py before any of these are used).
guild_manager = GuildManager(db_manager)
audit_log = AuditLog(db_manager)

logger = logging.getLogger(__name__)


async def _on_premium_state_change(scope: str, scope_id: str) -> None:
    """Drop GuildManager's cached premium/limits for a guild whose state just changed, so a
    grant/revoke/entitlement event is reflected on the next read instead of after the TTL.

    Then record (or clear) the guild's premium lapse straight away, so a lapse found by a
    reconcile or an expiry refresh - which fire no bot event - starts its grace period at
    once instead of the server running free until the next lapse sweep. The admins are told
    by that sweep (commands/forward/premium_lapse.py). A failure here only delays the
    record to the sweep."""
    if scope != SCOPE_GUILD:
        return
    guild_manager._invalidate_premium(str(scope_id))
    try:
        await guild_manager.check_premium_lapse(str(scope_id))
    except Exception as e:
        logger.warning(f"Premium lapse check after a state change failed for guild {scope_id}: {describe_error(e)}", exc_info=traceback_for(e))


# Entitlement-backed premium (per-guild today, per-user ready). Recompute invalidates the
# guild premium cache via the hook above. Real tier ordering is supplied by the cog from its
# per-bot SKU map; the master default is unranked.
premium_manager = PremiumManager(
    db_manager,
    db_name="discord_forwarding_bot",
    legacy_subscriptions_collection="premium_subscriptions",
    on_state_change=_on_premium_state_change,
)


__all__ = [
    "db_manager",
    "guild_manager",
    "audit_log",
    "premium_manager",
    "GuildManager",
    "AuditLog",
    "PremiumManager",
    "PremiumState",
    "DatabaseConnectionError",
    "DatabaseOperationError",
]
