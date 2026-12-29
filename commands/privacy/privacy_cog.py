"""
Privacy Cog - /privacy command for Stygian-Relay.

Uses the shared admin.views.privacy_panel.PrivacySession for tabbed
Overview / Toggles / Delete Data navigation.
"""

import discord
from discord import app_commands
from discord.ext import commands

from admin.views.base import with_support_line
from admin.views.privacy_panel import (
    PrivacyDeleteResult,
    PrivacyPanelConfig,
    PrivacySession,
    PrivacyToggleDef,
)
from commands.help.help_content import DASHBOARD_URL
from commands.privacy.privacy_actions import (
    delete_user_data,
    get_privacy_flags,
    set_privacy_flag,
)
from storage.log import get_logger
from utils.assets import ART_PRIVACY, relay_picture

logger = get_logger("PrivacyCog")

_TOGGLES = (
    PrivacyToggleDef(
        key="all",
        label="Leave me out of relaying entirely",
        description="Covers both switches below in the selected scope: nothing you post is relayed, and no forwarded copy carries your name.",
        is_master=True,
    ),
    PrivacyToggleDef(
        key="relay_messages",
        label="Do not relay my messages",
        description="Nothing you post in a watched channel in the selected scope is copied anywhere, by any rule.",
    ),
    PrivacyToggleDef(
        key="show_name",
        label="Do not show my name on forwarded copies",
        description="Your messages are still copied without your name, though the link back to your original post remains.",
    ),
)


class PrivacyCog(commands.Cog):
    """User-facing privacy toggles and data deletion for Stygian-Relay."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _build_config(self) -> PrivacyPanelConfig:
        async def _get_toggles(user_id: int, guild_id: int | None) -> dict[str, bool]:
            return await get_privacy_flags(self.bot, user_id, guild_id)

        async def _set_toggle(
            user_id: int, guild_id: int | None, key: str, value: bool
        ) -> dict[str, bool]:
            return await set_privacy_flag(self.bot, user_id, guild_id, key, value)

        async def _delete_data(
            user_id: int, guild_id: int | None
        ) -> PrivacyDeleteResult:
            counts = await delete_user_data(self.bot, user_id, guild_id)
            total = counts.get("rules_unnamed", 0)
            noun = "rule" if total == 1 else "rules"
            return PrivacyDeleteResult(
                total=total,
                summary=f"- Removed your ID from **{total}** forwarding {noun}.",
                empty_message="No forwarding rule named you in that scope, so nothing needed changing.",
                footer="Copies already posted into Discord channels stay there - ask that server's staff to remove them.",
            )

        return PrivacyPanelConfig(
            bot_name="Stygian Relay",
            stored_summary=(
                "- Your privacy switches\n"
                "- Any forwarding rule filter that explicitly names your user ID\n"
                "- Admin audit entries and premium purchase receipts (if applicable)\n"
                "- Technical logs, which can hold your name and ID, and your IP address when you use "
                "the dashboard. Old log files are deleted automatically"
            ),
            not_stored_summary=(
                "- The messages it forwards (for 90 days it keeps a reference to the original "
                "message, never its text or author)\n"
                "- Your DMs, email address or location\n"
                "- Who wrote a message it could not forward: it notes the rule, the channel and the "
                "missing permission for the server's admins, until the rule works again"
            ),
            toggles=_TOGGLES,
            toggles_intro=(
                "Use the scope button below to choose **this server** or **all servers**. "
                "Switches only affect future messages; copies already posted in Discord channels stay there."
            ),
            delete_summary=(
                "- Removes your user ID from every forwarding rule's allow/deny filter list\n"
                "- **Note:** Removing yourself from a rule's deny list means that rule stops blocking you; use the **Toggles** tab to stop being relayed."
            ),
            delete_keeps=(
                "- Copies already posted into Discord channels (Relay does not own them)\n"
                "- Your privacy switches above, admin audit entries, and premium receipts\n"
                "- Technical logs, which are deleted on their own schedule"
            ),
            dashboard_url=f"{DASHBOARD_URL}/me/privacy",
            get_toggles=_get_toggles,
            set_toggle=_set_toggle,
            delete_data=_delete_data,
            # The privacy crest beside the panel's title; the engine draws it.
            picture=relay_picture(ART_PRIVACY),
        )

    @app_commands.command(name="privacy", description="View and manage your stored data and relay privacy toggles")
    @app_commands.checks.cooldown(1, 60.0)
    async def privacy(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        session = PrivacySession(
            self._build_config(),
            user_id=interaction.user.id,
            guild_id=interaction.guild.id,
            guild_name=interaction.guild.name,
        )
        await session.start(interaction)

    @privacy.error
    async def privacy_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        if isinstance(error, app_commands.CommandOnCooldown):
            message = f"Please wait {error.retry_after:.0f} seconds before using this command again."
        else:
            logger.error(
                f"Privacy command error: {error}",
                exc_info=(type(error), error, error.__traceback__),
            )
            message = with_support_line("An unexpected error occurred.")
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException as exc:
            logger.warning(f"Could not send /privacy error reply: {exc}")


async def setup(bot: commands.Bot):
    await bot.add_cog(PrivacyCog(bot))
