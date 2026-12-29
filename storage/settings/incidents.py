"""The bot process's one store of open permission failures (bot-owned seam, 2026-12-29).

The runtime guard and the admin panel (``PERMISSION_INCIDENTS``) both use ``get_incidents()``:
the store remembers which failures it already closed, so a working rule costs no database
write, and that only holds while everything in the process shares one instance.

A rule's failures are kept under the server that owns the rule, one record per side (its
source, its destination) and rule id. ``close_rule_incidents`` is for a rule that was deleted
or no longer uses the channel that failed.
"""

from __future__ import annotations

from typing import Any, Iterable

from storage.permissions import ProcessIncidents
from storage.settings.permissions import RULE_FAILURE_FEATURES

#: The registry key in ``storage/settings/collections.py``.
INCIDENTS_COLLECTION_KEY = "permission_incidents"

get_incidents = ProcessIncidents(INCIDENTS_COLLECTION_KEY)


async def close_rule_incidents(guild_id: Any, rule_id: Any,
                               features: Iterable[str] = RULE_FAILURE_FEATURES) -> None:
    """Close one rule's open failures on the sides named (both by default), through the
    guard's write ordering so no failure still being written comes back."""
    import discord

    from storage.permissions.guard import clear_incident

    for key in features:
        await clear_incident(discord.Object(id=int(guild_id)), key, target=str(rule_id))


async def forget_if_left(bot: Any, owner: Any, feature: str, *, target: Any = None,
                         failed_in: Any = None) -> None:
    """Take back a failure just recorded when the bot is no longer in the server it is kept
    under (``owner``) or the one it happened in (``failed_in``, default ``owner``).

    A server's records are deleted the moment the bot leaves it. A message that was already on
    its way is refused after that, and nothing would ever remove its record. Called right
    after the guarded call, through the same write ordering, so it always follows that write."""
    from storage.permissions.guard import clear_incident

    if all(bot.get_guild(int(g.id)) is not None for g in (owner, failed_in or owner)):
        return
    await clear_incident(owner, feature, target=target, defer_incidents=True)
