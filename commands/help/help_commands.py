"""
Help Command System

/help - ephemeral Components v2 panel: one accent-colored container per page
(Section + Thumbnail header, Separator, body text) with a category select for
navigation, a dashboard link, and a close button. Each select interaction
builds a fresh view and edits the original message, matching the admin panel
pattern. Category content lives in help_content.py.
"""

import logging
import os
from pathlib import Path

import discord
from discord import ui, app_commands
from discord.ext import commands

from commands.common.interaction_errors import SupportAwareViewMixin
from utils.assets import art_path
from utils.holiday_art import holiday_for_guild
from commands.help.help_content import (
    CATEGORIES,
    CATEGORY_ORDER,
    DASHBOARD_URL,
    DEFAULT_CATEGORY,
    SUPPORT_INVITE_URL,
    SUPPORT_LINE,
    WIKI_URL,
)

logger = logging.getLogger("Help")

# Relay ships no help artwork yet, so every category sets thumbnail=None and
# falls back to the bot avatar. The path is here for when assets are added.
ASSETS_DIR = Path(__file__).parent.parent.parent / "assets"


# Shown under a page whose picture had to be dropped. Discord checks Attach Files even
# on an ephemeral reply, so without it the whole reply would be refused.
MISSING_ATTACH_NOTE = (
    "-# This page's picture is hidden because I am missing the **Attach Files** "
    "permission here. An admin can grant it to my role."
)


def _usage_id(name: str) -> str:
    """``relay:help:<name>:<nonce>``. The first three segments are the stable name the usage
    counter records (``commands/common/usage_tracking.py``). The nonce keeps every render's ids
    unique, as discord.py's own random ids did: picking a category edits the message with a
    fresh view and then stops the old one, and discord.py files both views' components under
    the same message by custom_id, so a repeated id would be unregistered by that stop."""
    return f"relay:help:{name}:{os.urandom(16).hex()}"


def can_attach_files(interaction: discord.Interaction) -> bool:
    """May a reply to this interaction carry a file?

    ``app_permissions`` is what the bot holds where the interaction happened (Discord
    grants Attach Files automatically in DMs). Missing data counts as allowed, which
    is how /help behaved before this check existed.
    """
    perms = getattr(interaction, "app_permissions", None)
    return perms is None or bool(perms.attach_files)


class RelayHelpView(SupportAwareViewMixin, ui.LayoutView):
    """Ephemeral help panel with a category-selector dropdown."""

    def __init__(
        self,
        bot: commands.Bot,
        is_admin: bool,
        current_key: str = DEFAULT_CATEGORY,
        can_attach: bool = True,
        timeout: float = 300.0,
        holiday: str | None = None,
    ):
        super().__init__(timeout=timeout)
        # The holiday whose version of the page crest this server is shown, or None
        # (utils/holiday_art.py: asked for when /help opens and on every category pick).
        self.holiday = holiday
        self.bot = bot
        self.is_admin = is_admin
        category = CATEGORIES.get(current_key)
        if category is None or (category.admin_only and not is_admin):
            current_key = DEFAULT_CATEGORY
        self.current_key = current_key
        # False when the bot lacks Attach Files here: pictures are dropped.
        self.can_attach = can_attach
        # Files the sender must attach alongside this view (page thumbnail).
        self.files: list[discord.File] = []
        self._populate()

    def _visible_keys(self) -> list[str]:
        return [
            key for key in CATEGORY_ORDER
            if self.is_admin or not CATEGORIES[key].admin_only
        ]

    def _populate(self) -> None:
        category = CATEGORIES[self.current_key]

        if category.thumbnail and self.can_attach:
            media = f"attachment://{category.thumbnail}"
            self.files = [
                discord.File(
                    art_path(category.thumbnail, self.holiday) or ASSETS_DIR / category.thumbnail,
                    filename=category.thumbnail,
                )
            ]
        else:
            media = str(self.bot.user.display_avatar.url)
            self.files = []

        header = ui.Section(accessory=ui.Thumbnail(media=media))
        header.add_item(ui.TextDisplay(f"# {category.emoji} {category.label}"))
        header.add_item(ui.TextDisplay(category.blurb))

        container = ui.Container()
        container.accent_color = category.accent
        container.add_item(header)
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(category.body))
        if category.thumbnail and not self.can_attach:
            container.add_item(ui.TextDisplay(MISSING_ATTACH_NOTE))
        self.add_item(container)

        select = ui.Select(
            custom_id=_usage_id("category"),
            placeholder="Pick a help category...",
            options=[
                discord.SelectOption(
                    label=CATEGORIES[key].label,
                    value=key,
                    description=CATEGORIES[key].description,
                    emoji=CATEGORIES[key].emoji,
                    default=(key == self.current_key),
                )
                for key in self._visible_keys()
            ],
        )
        select.callback = self._on_select
        self.add_item(ui.ActionRow(select))

        dashboard_btn = ui.Button(label="Dashboard", url=DASHBOARD_URL)
        # This bot's own invite, so joining through it gives the member this bot's role.
        support_btn = ui.Button(label="Support Server", url=SUPPORT_INVITE_URL)
        wiki_btn = ui.Button(label="Wiki", url=WIKI_URL)
        close_btn = ui.Button(
            label="Close", style=discord.ButtonStyle.secondary, custom_id=_usage_id("close")
        )
        close_btn.callback = self._on_close
        self.add_item(ui.ActionRow(dashboard_btn, wiki_btn, support_btn, close_btn))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        selected = (interaction.data or {}).get("values", [DEFAULT_CATEGORY])[0]
        # Asked again on every pick, never taken from when /help opened: a member who lost
        # panel access since then gets only the pages everyone gets (2026-12-20).
        is_admin = await HelpCommands._is_admin(interaction)
        refreshed = RelayHelpView(
            self.bot,
            is_admin,
            current_key=selected,
            can_attach=can_attach_files(interaction),
            timeout=self.timeout or 300.0,
            holiday=await holiday_for_guild(getattr(interaction, "guild_id", None)),
        )
        await interaction.response.edit_message(
            view=refreshed, attachments=refreshed.files
        )
        self.stop()

    async def _on_close(self, interaction: discord.Interaction) -> None:
        closed = ui.LayoutView()
        closed.add_item(ui.TextDisplay("Help closed. Run /help any time."))
        await interaction.response.edit_message(view=closed, attachments=[])
        self.stop()


class HelpCommands(commands.Cog):
    """Public /help command. Ephemeral, browses categories via dropdown."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        logger.info("HelpCommands cog initialized")

    @staticmethod
    async def _is_admin(interaction: discord.Interaction) -> bool:
        """Does this member get the admin help page?

        Uses the same answer as the /admin panel (``bindings.resolve_panel_role``), so a
        holder of the configured Manager Role - who can open and use the whole panel - is
        not told the admin commands do not exist, and Manage Server qualifies too. Asked
        when /help opens AND on every category pick (2026-12-20). Fails closed: no server,
        or a lookup that fails, is no admin page (the member still gets every member page).
        """
        if getattr(interaction, "guild_id", None) is None:
            return False
        try:
            from admin.settings.bindings import resolve_panel_role

            return await resolve_panel_role(interaction.user, interaction.guild_id) == "admin"
        except Exception as e:                       # noqa: BLE001 - help must still render
            logger.warning("Panel-role lookup failed for /help, showing member pages only: %s", e)
            return False

    @app_commands.command(name="help", description="\N{BOOKS} View bot commands and documentation")
    @app_commands.guild_only()
    async def help(self, interaction: discord.Interaction):
        try:
            is_admin = await self._is_admin(interaction)
            view = RelayHelpView(
                self.bot, is_admin, can_attach=can_attach_files(interaction),
                holiday=await holiday_for_guild(getattr(interaction, "guild_id", None)),
            )
            await interaction.response.send_message(
                view=view, files=view.files, ephemeral=True
            )
            logger.info(
                "Help command invoked by %s (admin: %s)", interaction.user, is_admin
            )
        except Exception as e:
            logger.error(f"Error in help command: {e}", exc_info=True)
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "An error occurred while loading the help menu. Please try again later."
                    f"\n\n{SUPPORT_LINE}",
                    ephemeral=True,
                )


async def setup(bot: commands.Bot):
    await bot.add_cog(HelpCommands(bot))
    logger.info("HelpCommands cog loaded successfully")
