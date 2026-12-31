"""Delete Server Data: the admin panel entry that empties this server's stored data.

Bot-owned (2026-12-30, after TheCodex, EcomRebuild and ImperialReminder). Alone under the
panel's Danger Zone divider: it deletes what the bot stores for the server the admin is in and
puts every setting back to its default. The bot stays in the server.

What is deleted is the departed-server purge's own steps (``startup/bot.py::reset_guild_data``).
Two differences: today's copy count stays, or this would hand out a fresh daily limit, and the
settings document and server record are written again, because the bot is still here.

The node is the engine's ``scoped_guild_action`` (``admin/actions/structure/scoped.py``):
Manage Server is checked on the pick, on Confirm and on the form's submit (the Manager Role is
not enough), the admin types the server id, a run that did not finish is never reported as done,
and one audit entry is written.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

import discord

from ..actions.structure import scoped_guild_action
from ..auth import manage_guild_pre_check_saying

logger = logging.getLogger("admin.server_data")

NODE_KEY = "delete_server_data"
NODE_LABEL = "Delete Server Data"
NODE_DESCRIPTION = "Delete this server's rules, settings and usage counts, and start over."

CONFIRM_TEXT = (
    "This deletes what this bot stores for this server: every forwarding rule, every setting, "
    "the list of servers allowed to forward into this one, the notes of failed copies and the "
    "daily usage counts.\n\n"
    "Nothing is forwarded until you add rules again. Rules in **other servers** that copy into "
    "this one stop too, until you allow those servers again. The **Manager Role** and the "
    "**Log Channel** are cleared.\n\n"
    "Kept: premium, members' own privacy choices, the change history (each entry is deleted "
    "after a year), the records of copied and blocked messages (deleted after 90 days) and "
    "today's message count, so the daily limit does not start over. Copies already posted in "
    "Discord stay. The server's name, icon and member count are saved again right away, because "
    "the bot is still here.\n\n"
    "This cannot be undone."
)

SUCCESS_TEXT = (
    "This server's stored data has been deleted, apart from what the confirmation listed as "
    "kept, and every setting is back to its default. Open **Forwarding Rules** to start again."
)

FAILURE_TEXT = (
    "Not all of this server's data could be deleted. Some of it may already be gone. "
    f"Run **{NODE_LABEL}** again to finish; anything already deleted is skipped."
)

PRE_CHECK_SENTENCE = (
    "Only members with the **Manage Server** permission can delete this server's data."
)

AUDIT_VALUE = "all server data deleted, settings back to defaults"


async def _reset_server(guild: discord.Guild, interaction: discord.Interaction) -> Dict[str, Any]:
    """The engine action's runner. ``ok`` only when every delete went through."""
    from startup.bot import reset_guild_data  # lazy: the bot instance, not needed to draw a panel

    if not await reset_guild_data(guild):
        return {"ok": False, "message": FAILURE_TEXT}
    logger.info(f"Delete Server Data finished for guild {guild.id} (by user {interaction.user.id})")
    return {"ok": True, "message": SUCCESS_TEXT, "audit": AUDIT_VALUE}


DELETE_SERVER_DATA = scoped_guild_action(
    NODE_KEY,
    label=NODE_LABEL,
    description=NODE_DESCRIPTION,
    runner=_reset_server,
    typed_confirm=lambda guild: str(guild.id),
    confirm_text=CONFIRM_TEXT,
    pre_check=manage_guild_pre_check_saying(PRE_CHECK_SENTENCE),
    audit_action="delete",
)
DELETE_SERVER_DATA.category_group = "danger"
