# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
Shared /privacy panel UI using Discord Components v2.

Provides a consistent, ephemeral privacy & data control panel across all bots:
- Tab-button navigation: Overview | Toggles (optional) | Delete Data | Dismiss
- Inline Section toggle buttons that save immediately and refresh the panel
- Type-DELETE Modal confirmation for permanent data erasure

This is engine code - vendored byte-for-byte into every bot via sync_admin_engine.py.
Each bot provides its own PrivacyPanelConfig (copy, toggle definitions, callbacks).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional, Sequence

import discord

from .base import (
    NOTICE_COLOR,
    READONLY_COLOR,
    SupportAwareLayoutView,
    SupportAwareModal,
    build_failure_notice_layout,
    build_notice_layout,
    cid,
    create_empty_layout,
    safe_edit,
    with_support_line,
)
from .panel_views import PictureSource, ScreenPicture, set_screen_picture

logger = logging.getLogger("PrivacyPanel")


@dataclass(slots=True)
class PrivacyToggleDef:
    """Definition of a single privacy opt-out toggle."""

    key: str
    label: str
    description: str
    is_master: bool = False


@dataclass(slots=True)
class PrivacyDeleteResult:
    """Structured outcome returned by a bot's delete_data callback, which may
    instead raise PrivacyDeleteRefused (deleted nothing, the member reads why)
    or any other exception (the panel shows "Deletion Failed ... try again")."""

    total: int
    summary: str = ""
    empty_message: str = "No data was found for your account. You are already clean."
    footer: str = ""
    # The result screen's heading and first line, for a bot that takes a name off its
    # records rather than deleting them. ``{scope}`` is the scope the member chose.
    title: str = "Data Deleted"
    message: str = "Your data has been removed from {scope}."


class PrivacyDeleteRefused(Exception):
    """Raised by a bot's delete_data to refuse the deletion with a reason the
    member reads (``str(exc)``). The bot must not have deleted anything."""


@dataclass
class PrivacyPanelConfig:
    """Per-bot specification for the /privacy panel."""

    bot_name: str
    stored_summary: str
    not_stored_summary: str
    delete_summary: str
    delete_keeps: str
    delete_data: Callable[[int, Optional[int]], Awaitable[PrivacyDeleteResult]]
    toggles: Sequence[PrivacyToggleDef] = field(default_factory=tuple)
    toggles_intro: str = ""
    dashboard_url: str = ""
    get_toggles: Optional[Callable[[int, Optional[int]], Awaitable[dict[str, bool]]]] = None
    set_toggle: Optional[Callable[[int, Optional[int], str, bool], Awaitable[dict[str, bool]]]] = None
    overview_extra: Optional[Callable[[int, int], Awaitable[str]]] = None
    delete_preflight: Optional[Callable[[int, Optional[int]], Awaitable[str]]] = None
    timeout: float = 120.0
    # Optional picture shown as the thumbnail beside the panel's title on the
    # Overview, Toggles and Delete Data screens and the deletion result: a path, or a
    # zero-argument callable returning a path or None, resolved on every draw. Sent as
    # an attachment (``attachment://<name>``), never a hosted URL. Uploaded with each
    # draw of a pictured screen (replacing the message's files, never stacked);
    # removed on Dismiss, expiry and the refusal or failure notice. Drawn without it
    # (no error) in a DM, without Attach Files, when the file is missing or
    # unreadable or not a png, jpg, gif or webp image, and when Discord refuses the
    # draw with it (any 4xx but 401, 404 and 429, so a refused upload or a rejected
    # layout; then not tried again on this panel). None draws every screen exactly
    # as before.
    picture: Optional[PictureSource] = None


class _PrivacyLayoutView(SupportAwareLayoutView):
    """LayoutView locked to the user who opened /privacy, with expiry handling."""

    def __init__(self, session: "PrivacySession", *, timeout: Optional[float]):
        super().__init__(timeout=timeout)
        self._session = session

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self._session.user_id:
            try:
                await interaction.response.send_message(
                    view=build_notice_layout(
                        "Not Your Panel",
                        "Run `/privacy` yourself to view and manage your own data.",
                    ),
                    ephemeral=True,
                )
            except discord.HTTPException as exc:
                logger.debug("could not send privacy lock notice: %s", exc)
            return False
        return True

    async def on_timeout(self) -> None:
        await self._session._handle_timeout(self)


class _DeleteConfirmModal(SupportAwareModal):
    """Modal requiring the member to type DELETE before erasing data."""

    # Seconds the confirm box stays listening. discord.py's Modal default is no
    # timeout, so a box the member closed without submitting was never released.
    CONFIRM_TIMEOUT = 120.0

    def __init__(self, session: "PrivacySession", guild_id: Optional[int], scope_label: str):
        title = "Delete Data (This Server)" if guild_id is not None else "Delete Data (All Servers)"
        super().__init__(title=title, timeout=self.CONFIRM_TIMEOUT)
        self._session = session
        self._guild_id = guild_id
        self._scope_label = scope_label
        self.confirm_input = discord.ui.TextInput(
            label="Type DELETE in all caps to confirm",
            placeholder="DELETE",
            required=True,
            min_length=1,
            max_length=16,
            style=discord.TextStyle.short,
        )
        self.add_item(self.confirm_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.confirm_input.value.strip() != "DELETE":
            await interaction.response.send_message(
                view=build_notice_layout(
                    "Deletion Cancelled",
                    "You must type `DELETE` in all caps to confirm. Nothing was removed.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        await self._session._execute_delete(interaction, self._guild_id, self._scope_label)


class PrivacySession:
    """Stateful controller for one member's /privacy interaction."""

    TAB_OVERVIEW = "overview"
    TAB_TOGGLES = "toggles"
    TAB_DELETE = "delete"

    def __init__(
        self,
        config: PrivacyPanelConfig,
        *,
        user_id: int,
        guild_id: int,
        guild_name: str = "this server",
    ):
        self.config = config
        self.user_id = user_id
        self.guild_id = guild_id
        self.guild_name = guild_name
        self.active_tab: str = self.TAB_OVERVIEW
        self.toggle_scope_all: bool = False
        self.message: Optional[discord.Message] = None
        self._active_view: Optional[_PrivacyLayoutView] = None
        self._closed: bool = False
        self._guild_flags: dict[str, bool] = {}
        self._global_flags: dict[str, bool] = {}
        self._flags_loaded: bool = False
        self._status_note: str = ""
        self._overview_extra_text: str = ""
        self._delete_preflight_text: str = ""
        # Which picture the panel message carries (see ScreenPicture).
        self._picture = ScreenPicture()

    @property
    def has_toggles(self) -> bool:
        return bool(self.config.toggles and self.config.get_toggles and self.config.set_toggle)

    async def start(self, interaction: discord.Interaction) -> None:
        """Load initial state and send the ephemeral /privacy panel.

        The command is answered before anything is read: loading the toggles can
        outlast Discord's 3 second window on a busy bot. An unanswered interaction
        is deferred EPHEMERALLY (a public defer would make the panel public) and the
        panel is then drawn into that deferred response, the way /admin panel opens.
        A caller that already answered gets the panel as a followup, as before.
        """
        if interaction.response.is_done():
            await self._load_initial_data()
            view = self._build_current_view()
            self.message = await self._picture.draw(
                interaction.followup.send, view,
                interaction=interaction, new_message=True, ephemeral=True, wait=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._load_initial_data()
        view = self._build_current_view()
        await self._picture.draw(
            interaction.edit_original_response, view, interaction=interaction,
        )
        self.message = await interaction.original_response()

    async def _load_initial_data(self) -> None:
        if self.has_toggles and self.config.get_toggles is not None:
            try:
                self._guild_flags = dict(
                    await self.config.get_toggles(self.user_id, self.guild_id)
                )
                self._global_flags = dict(
                    await self.config.get_toggles(self.user_id, None)
                )
                self._flags_loaded = True
            except Exception:
                logger.exception("failed to load privacy toggles for user %s", self.user_id)
                self._guild_flags = {}
                self._global_flags = {}
                self._flags_loaded = False

        if self.config.overview_extra is not None:
            try:
                self._overview_extra_text = (
                    await self.config.overview_extra(self.user_id, self.guild_id)
                ).strip()
            except Exception:
                logger.exception("failed to load privacy overview extra for user %s", self.user_id)
                self._overview_extra_text = ""

    def _master_key(self) -> Optional[str]:
        for t in self.config.toggles:
            if t.is_master:
                return t.key
        return None

    def _active_opt_out_count(self) -> int:
        if not self.has_toggles or not self._flags_loaded:
            return 0
        master_key = self._master_key()
        if master_key and (
            self._global_flags.get(master_key, False)
            or self._guild_flags.get(master_key, False)
        ):
            return len(self.config.toggles)
        return sum(
            1
            for t in self.config.toggles
            if self._global_flags.get(t.key, False)
            or self._guild_flags.get(t.key, False)
        )

    def _build_nav_row(self) -> discord.ui.ActionRow:
        row = discord.ui.ActionRow()

        overview_btn = discord.ui.Button(
            label="Overview",
            style=(
                discord.ButtonStyle.primary
                if self.active_tab == self.TAB_OVERVIEW
                else discord.ButtonStyle.secondary
            ),
            disabled=self.active_tab == self.TAB_OVERVIEW,
            custom_id=cid("privacy", "tab", self.TAB_OVERVIEW),
        )
        overview_btn.callback = self._make_tab_callback(self.TAB_OVERVIEW)
        row.add_item(overview_btn)

        if self.has_toggles:
            toggles_btn = discord.ui.Button(
                label="Toggles",
                style=(
                    discord.ButtonStyle.primary
                    if self.active_tab == self.TAB_TOGGLES
                    else discord.ButtonStyle.secondary
                ),
                disabled=self.active_tab == self.TAB_TOGGLES,
                custom_id=cid("privacy", "tab", self.TAB_TOGGLES),
            )
            toggles_btn.callback = self._make_tab_callback(self.TAB_TOGGLES)
            row.add_item(toggles_btn)

        delete_btn = discord.ui.Button(
            label="Delete Data",
            style=(
                discord.ButtonStyle.danger
                if self.active_tab == self.TAB_DELETE
                else discord.ButtonStyle.secondary
            ),
            disabled=self.active_tab == self.TAB_DELETE,
            custom_id=cid("privacy", "tab", self.TAB_DELETE),
        )
        delete_btn.callback = self._make_tab_callback(self.TAB_DELETE)
        row.add_item(delete_btn)

        dismiss_btn = discord.ui.Button(
            label="Dismiss",
            style=discord.ButtonStyle.secondary,
            custom_id=cid("privacy", "close"),
        )
        dismiss_btn.callback = self._on_dismiss
        row.add_item(dismiss_btn)

        return row

    def _make_tab_callback(
        self, target_tab: str
    ) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def _callback(interaction: discord.Interaction) -> None:
            # Answer the press first (a deferred update: nothing is posted), then
            # read, then redraw this message through edit_original_response.
            await interaction.response.defer()
            self.active_tab = target_tab
            self._status_note = ""
            if target_tab == self.TAB_DELETE and self.config.delete_preflight is not None:
                try:
                    self._delete_preflight_text = (
                        await self.config.delete_preflight(self.user_id, self.guild_id)
                    ).strip()
                except Exception:
                    logger.exception("privacy delete preflight failed for user %s", self.user_id)
                    self._delete_preflight_text = ""
            view = self._build_current_view()
            await self._picture.draw(interaction.edit_original_response, view, interaction=interaction)

        return _callback

    def _make_toggle_callback(
        self, toggle_def: PrivacyToggleDef, new_value: bool
    ) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def _callback(interaction: discord.Interaction) -> None:
            if self.config.set_toggle is None:
                return
            # Answer the press before the save (a deferred update), then redraw
            # this message through edit_original_response.
            await interaction.response.defer()
            scope_guild_id = None if self.toggle_scope_all else self.guild_id
            scope_text = "all servers" if self.toggle_scope_all else self.guild_name
            try:
                updated = await self.config.set_toggle(
                    self.user_id, scope_guild_id, toggle_def.key, new_value
                )
                if self.toggle_scope_all:
                    self._global_flags = dict(updated)
                else:
                    self._guild_flags = dict(updated)
                self._flags_loaded = True
                state_word = "ON" if new_value else "OFF"
                self._status_note = (
                    f"Saved ({scope_text}): **{toggle_def.label}** is now **{state_word}**."
                )
            except Exception:
                logger.exception(
                    "failed to save privacy toggle %s for user %s",
                    toggle_def.key,
                    self.user_id,
                )
                self._status_note = with_support_line(
                    "Could not save that change. Please try again."
                )
            view = self._build_current_view()
            await self._picture.draw(interaction.edit_original_response, view, interaction=interaction)

        return _callback

    async def _on_switch_toggle_scope(self, interaction: discord.Interaction) -> None:
        self.toggle_scope_all = not self.toggle_scope_all
        self._status_note = ""
        view = self._build_current_view()
        await self._picture.draw(interaction.response.edit_message, view, interaction=interaction)

    async def _on_dismiss(self, interaction: discord.Interaction) -> None:
        self._closed = True
        if self._active_view is not None:
            self._active_view.stop()
        layout = create_empty_layout("Privacy panel dismissed.")
        await self._picture.draw(interaction.response.edit_message, layout, interaction=interaction)

    def _make_delete_modal_callback(
        self, scope_guild_id: Optional[int], scope_label: str
    ) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def _callback(interaction: discord.Interaction) -> None:
            modal = _DeleteConfirmModal(self, scope_guild_id, scope_label)
            await interaction.response.send_modal(modal)

        return _callback

    async def _execute_delete(
        self,
        interaction: discord.Interaction,
        scope_guild_id: Optional[int],
        scope_label: str,
    ) -> None:
        # The deletion and the drawing of its result are separate steps: once the
        # data is gone, a failure to show the result (an expired or refused edit)
        # is logged and never reported to the member as a failed deletion.
        try:
            result = await self.config.delete_data(self.user_id, scope_guild_id)
        except PrivacyDeleteRefused as refused:
            # Not an error: the bot deleted nothing and says why. The panel
            # closes on the reason; /privacy can be opened again at any time.
            logger.info(
                "privacy delete refused for user %s (guild=%s)", self.user_id, scope_guild_id
            )
            self._closed = True
            if self._active_view is not None:
                self._active_view.stop()
            try:
                await self._picture.draw(
                    interaction.edit_original_response,
                    build_notice_layout("Data Not Deleted", str(refused)),
                    interaction=interaction,
                )
            except discord.HTTPException as exc:
                logger.warning("could not show the privacy delete refusal: %s", exc)
            return
        except Exception:
            logger.exception(
                "failed to delete user data for user %s (guild=%s)",
                self.user_id,
                scope_guild_id,
            )
            failure_view = build_failure_notice_layout(
                "Deletion Failed",
                "An error occurred while deleting your data. Please try again later.",
            )
            await self._picture.draw(interaction.edit_original_response, failure_view, interaction=interaction)
            return

        self._closed = True
        if self._active_view is not None:
            self._active_view.stop()
        try:
            result_view = self._build_result_view(result, scope_label)
            await self._picture.draw(interaction.edit_original_response, result_view, interaction=interaction)
        except Exception:
            logger.exception(
                "deleted user data for user %s (guild=%s) but could not show the result",
                self.user_id,
                scope_guild_id,
            )

    async def _handle_timeout(self, timed_out_view: _PrivacyLayoutView) -> None:
        if self._closed or timed_out_view is not self._active_view:
            return
        self._closed = True
        if self.message is not None:
            expired = create_empty_layout(
                "This privacy panel has expired. Use `/privacy` again to open a new one."
            )
            # The expired notice has no picture: one on the message is removed.
            if await safe_edit(self.message, view=expired, **self._picture.clearing_kwargs()):
                self._picture.forget()

    def _build_current_view(self) -> _PrivacyLayoutView:
        if self._active_view is not None:
            self._active_view.stop()

        view = _PrivacyLayoutView(self, timeout=self.config.timeout)
        if self.active_tab == self.TAB_TOGGLES and self.has_toggles:
            self._populate_toggles(view)
        elif self.active_tab == self.TAB_DELETE:
            self._populate_delete(view)
        else:
            self._populate_overview(view)

        view.add_item(self._build_nav_row())
        self._active_view = view
        return set_screen_picture(view, self.config.picture)

    def _populate_overview(self, view: _PrivacyLayoutView) -> None:
        container = discord.ui.Container(accent_color=READONLY_COLOR)
        container.add_item(
            discord.ui.TextDisplay(f"## {self.config.bot_name} - Privacy & Data")
        )
        container.add_item(
            discord.ui.TextDisplay(
                f"**What we store**\n{self.config.stored_summary.strip()}"
            )
        )
        container.add_item(
            discord.ui.TextDisplay(
                f"**What we do NOT store**\n{self.config.not_stored_summary.strip()}"
            )
        )

        if self._overview_extra_text:
            container.add_item(discord.ui.TextDisplay(self._overview_extra_text))

        if self.has_toggles:
            if not self._flags_loaded:
                status_line = "Could not load your current opt-out toggles right now."
            else:
                count = self._active_opt_out_count()
                if count == 0:
                    status_line = "All opt-out switches are currently **OFF**."
                elif count == len(self.config.toggles):
                    status_line = "All opt-out switches are currently **ON**."
                else:
                    noun = "switch" if count == 1 else "switches"
                    status_line = f"**{count}** opt-out {noun} currently **ON**."
            container.add_item(
                discord.ui.TextDisplay(f"**Your privacy switches**\n{status_line}")
            )

        if self.config.dashboard_url:
            container.add_item(discord.ui.Separator())
            link_section = discord.ui.Section(
                discord.ui.TextDisplay(
                    "Need a full JSON export or the complete privacy policy? Open the web dashboard."
                ),
                accessory=discord.ui.Button(
                    label="Open Dashboard",
                    style=discord.ButtonStyle.link,
                    url=self.config.dashboard_url,
                ),
            )
            container.add_item(link_section)

        view.add_item(container)

    def _populate_toggles(self, view: _PrivacyLayoutView) -> None:
        container = discord.ui.Container(accent_color=READONLY_COLOR)
        scope_label = "All Servers" if self.toggle_scope_all else self.guild_name
        header = f"## {self.config.bot_name} - Privacy Toggles ({scope_label})"
        if self.config.toggles_intro:
            header = f"{header}\n{self.config.toggles_intro.strip()}"
        container.add_item(discord.ui.TextDisplay(header))

        scope_btn = discord.ui.Button(
            label=(
                "Scope: All Servers (Switch to This Server)"
                if self.toggle_scope_all
                else "Scope: This Server (Switch to All Servers)"
            ),
            style=discord.ButtonStyle.primary,
            custom_id=cid("privacy", "scope", "toggle"),
        )
        scope_btn.callback = self._on_switch_toggle_scope
        scope_row = discord.ui.ActionRow()
        scope_row.add_item(scope_btn)
        container.add_item(scope_row)

        if not self._flags_loaded:
            container.add_item(
                discord.ui.TextDisplay(
                    with_support_line("Your privacy toggles could not be loaded right now.")
                )
            )
            view.add_item(container)
            return

        container.add_item(discord.ui.Separator())

        active_flags = self._global_flags if self.toggle_scope_all else self._guild_flags
        master_key = self._master_key()
        global_master_on = bool(master_key and self._global_flags.get(master_key, False))
        active_master_on = bool(master_key and active_flags.get(master_key, False))

        for toggle_def in self.config.toggles:
            raw_on = bool(active_flags.get(toggle_def.key, False))
            covered_globally = (
                not self.toggle_scope_all
                and (
                    global_master_on
                    or bool(self._global_flags.get(toggle_def.key, False))
                )
            )
            locked_by_master = active_master_on and not toggle_def.is_master
            locked = covered_globally or locked_by_master
            effective_on = True if locked else raw_on

            btn_label = "ON" if effective_on else "OFF"
            btn_style = (
                discord.ButtonStyle.danger
                if effective_on
                else discord.ButtonStyle.secondary
            )
            btn = discord.ui.Button(
                label=btn_label,
                style=btn_style,
                disabled=locked,
                custom_id=cid("privacy", "toggle", toggle_def.key),
            )
            if not locked:
                btn.callback = self._make_toggle_callback(toggle_def, not raw_on)

            section_text = f"**{toggle_def.label}**\n{toggle_def.description}"
            if covered_globally:
                section_text += "\n*Enabled across all servers (switch scope to All Servers to change).*"
            elif locked_by_master:
                section_text += "\n*Covered by the master switch above.*"
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(section_text),
                    accessory=btn,
                )
            )

        if self._status_note:
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay(self._status_note))

        view.add_item(container)

    def _populate_delete(self, view: _PrivacyLayoutView) -> None:
        container = discord.ui.Container(accent_color=NOTICE_COLOR)
        container.add_item(
            discord.ui.TextDisplay(f"## {self.config.bot_name} - Delete Your Data")
        )
        container.add_item(
            discord.ui.TextDisplay(
                f"**What is removed**\n{self.config.delete_summary.strip()}"
            )
        )
        container.add_item(
            discord.ui.TextDisplay(
                f"**What stays behind**\n{self.config.delete_keeps.strip()}"
            )
        )
        if self._delete_preflight_text:
            container.add_item(discord.ui.TextDisplay(self._delete_preflight_text))

        container.add_item(discord.ui.Separator())
        container.add_item(
            discord.ui.TextDisplay(
                "Choose a scope below. You will be asked to type `DELETE` to confirm. "
                "This action is **irreversible**."
            )
        )

        delete_guild_btn = discord.ui.Button(
            label="Delete My Data (This Server)",
            style=discord.ButtonStyle.danger,
            custom_id=cid("privacy", "delete", "guild"),
        )
        delete_guild_btn.callback = self._make_delete_modal_callback(
            self.guild_id, f"**{self.guild_name}**"
        )

        delete_all_btn = discord.ui.Button(
            label="Delete My Data (All Servers)",
            style=discord.ButtonStyle.danger,
            custom_id=cid("privacy", "delete", "all"),
        )
        delete_all_btn.callback = self._make_delete_modal_callback(None, "**all servers**")

        action_row = discord.ui.ActionRow()
        action_row.add_item(delete_guild_btn)
        action_row.add_item(delete_all_btn)
        container.add_item(action_row)

        view.add_item(container)

    def _build_result_view(
        self, result: PrivacyDeleteResult, scope_label: str
    ) -> SupportAwareLayoutView:
        view = SupportAwareLayoutView(timeout=None)
        container = discord.ui.Container(accent_color=READONLY_COLOR)
        if result.total == 0:
            container.add_item(discord.ui.TextDisplay("## No Data Found"))
            container.add_item(discord.ui.TextDisplay(result.empty_message))
        else:
            container.add_item(discord.ui.TextDisplay(f"## {result.title}"))
            container.add_item(
                discord.ui.TextDisplay(result.message.replace("{scope}", scope_label))
            )
            if result.summary.strip():
                container.add_item(discord.ui.TextDisplay(result.summary.strip()))
            if result.footer.strip():
                container.add_item(discord.ui.Separator())
                container.add_item(discord.ui.TextDisplay(result.footer.strip()))
        view.add_item(container)
        return set_screen_picture(view, self.config.picture)
