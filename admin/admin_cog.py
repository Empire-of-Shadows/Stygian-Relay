# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
Admin Commands Cog - Multi-Message Config Panel

Main cog with /admin panel command using Discord Components v2 LayoutViews.
Uses the PanelNode engine for all navigation -no per-feature view builders needed.

Message pattern:
  Message 1 (Overview):  Persistent full-detail server config overview. Always visible,
                          updates in-place when settings change.
  Message 2 (Settings):  Sent as followup when a category is selected. All navigation
                          and setting changes happen here. Auto-closed on new selection.
  Message 3 (Notices):   Ephemeral followup for errors, locks, permission failures.
"""

import inspect
import json
import time
import uuid
import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

# All bot-specific backends (config, audit, premium, cache invalidation, panel-role
# resolution, branding text) are reached through this per-bot seam, so this engine file
# stays byte-identical across every bot. Each bot ships its own
# admin/settings/bindings.py wiring these to its real backend.
from .settings.bindings import (
    OVERVIEW_FOOTER,
    SETUP_GUIDE_TEXT,
    audit_log_entry,
    get_setting,
    set_setting,
    invalidate_caches,
    is_premium,
    resolve_panel_role,
)
from .permission_checks import (
    assignable_role_missing_permissions,
    bot_guild_missing_permissions,
    channel_missing_permissions,
    check_assignable_role,
    check_bot_guild_permission,
    check_channel_permissions,
    check_role_permissions,
    clear_node_incident,
    feature_after_clear,
    feature_after_save,
    feature_missing_permissions,
    feature_page_note,
    feature_permission_problems,
    feature_save_refusal,
    feature_switch_on_refusal,
    grant_permissions_url,
    hidden_pick_text,
    join_permission_problems,
    LOCKED_TITLE,
    lock_closes_child,
    lock_descriptions,
    lock_page_for,
    NO_LOCK_PAGE,
    lock_reason_for,
    lock_save_refusal,
    locked_child_keys,
    menu_switch_refusal,
    toggle_lock_refusal,
    toggle_lock_text,
    needs_attention_text,
    node_feature,
    permission_grant_links_enabled,
    readiness_note,
    related_incident_notices,
    required_clear_notice,
    required_clear_switch_offs,
    role_missing_permissions,
    save_feature,
    switch_path,
    switch_path_after_save,
    switch_path_refusal,
    switch_page_note,
    switched_on_option_notes,
    usable_grant_link,
    with_grant_sentence,
)
from .actions.discord_objects.create import (
    channel_kind_for_types,
    create_channel,
    create_role,
    validate_role_name,
    validator_for_channel_kind,
)
from .settings.panel_configs import MAIN_PANEL
from .views.panel_engine import (
    EMPTY,
    NOT_SET,
    ONLY_CHILD_VALUES,
    PanelNode,
    ActionContext,
    PanelInputModal,
    build_menu_view,
    build_overview_view,
    build_select_view,
    build_select_block,
    PICKER_KINDS,
    build_modal_trigger_view,
    build_dual_modal_trigger_view,
    build_file_upload_view,
    build_dict_editor_view,
    build_dict_key_channel_view,
    build_dict_value_role_view,
    build_paginated_list_view,
    build_confirm_view,
    build_grouped_region_view,
    validate_panel,
    _PanelDualInputModal,
    _child_summary,
    _option_label,
    _get_default_option_value,
    mentionable_history,
    merged_picks,
)
from .views.base import (
    build_failure_notice_layout,
    build_notice_layout,
    build_premium_layout,
    cid,
    create_empty_layout,
    notice_container,
    with_support_line,
)
from .views.panel_views import PANEL_SESSION_ATTR, PanelSession, ScreenPicture
from .setup_notice import panel_access_role_phrase
from .auth import ensure_panel_access

logger = logging.getLogger("AdminCog")

# Node kinds whose handler answers the interaction itself, so a press that leads
# to one must reach it un-answered: a modal_input picked from a menu opens its
# text box (send_modal), and an action hands the interaction to bot-owned code
# that answers through interaction.response and may open a modal. Every other
# kind draws only through _send_or_edit, which also draws on an interaction
# that was acknowledged first.
_ANSWERS_ITSELF_KINDS = frozenset({"modal_input", "action"})

# The panel session an action handler (``on_run`` / ``list_extra_action``) was
# started from, while the engine awaits it. ``_send_or_edit`` falls back to it for a
# layout the handler did not register, so a handler's first screen, which replaces
# the menu or list it was opened from, removes that screen's picture.
_ACTION_SESSION: ContextVar[Optional[PanelSession]] = ContextVar("eos_admin_action_session", default=None)


# The largest whole number a browser reads exactly (2**53 - 1). Every Discord id is larger.
_JS_SAFE_INTEGER = 2 ** 53 - 1


def _ids_as_text(value: object) -> object:
    """``value`` with every Discord id held as a number turned into text, through lists
    and dicts. The pickers hand their ids over as integers, and an integer that long is
    rounded to a different id by a browser reading the change history. Ordinary numbers,
    true and false, and everything else are returned as they are."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if -_JS_SAFE_INTEGER <= value <= _JS_SAFE_INTEGER else str(value)
    if isinstance(value, dict):
        return {key: _ids_as_text(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ids_as_text(item) for item in value]
    return value


def _same_value(old: object, new: object) -> bool:
    """Whether a save left a setting as it was. A picker hands back text for a stored
    number (and the other way round), so scalars are compared as text."""
    if isinstance(old, dict) and isinstance(new, dict):
        return old.keys() == new.keys() and all(_same_value(old[k], new[k]) for k in old)
    if isinstance(old, (list, tuple)) and isinstance(new, (list, tuple)):
        return len(old) == len(new) and all(_same_value(a, b) for a, b in zip(old, new))
    if old is None or new is None or isinstance(old, (dict, list, tuple)) or isinstance(new, (dict, list, tuple)):
        return old is new
    return str(old) == str(new)


def _take_msg2_picture(session) -> Optional[ScreenPicture]:
    """Hand over the picture tracker of the message 2 being replaced (see
    ``PanelSession.take_msg2_picture``), or None for a session without picture
    tracking, whose old message 2 is then closed with the plain edit."""
    take = getattr(session, "take_msg2_picture", None)
    return take() if take is not None else None


def _bold_name(entity) -> str:
    """A role, channel or category name in bold for a markdown message, escaped so a
    ``*`` or ``_`` in it is shown as typed instead of breaking the formatting."""
    return f"**{discord.utils.escape_markdown(entity.name)}**"


def _created_entity_display(entity, *, is_role: bool, chan_kind: str) -> str:
    """How a role or channel the panel just created is named in its confirmation: a
    mention, except a category (which has none), shown as its bold name."""
    if not is_role and chan_kind == "category":
        return _bold_name(entity)
    return getattr(entity, "mention", _bold_name(entity))


# -- Grant links (permission_checks.grant_permissions_url) ------------------------
# A refusal for a permission the bot lacks server-wide offers a link button to
# Discord's authorize page, for a bot that opted in (PERMISSION_GRANT_LINKS in its
# bindings). With the flag off nothing below reads anything and every notice is
# built exactly as before.

async def _grant_link(cog, guild: discord.Guild, missing) -> Optional[str]:
    """The grant link for a refusal, or None.

    ``missing`` is a zero-argument callable returning the permission names behind
    the refusal (a list or set, or an awaitable of one). It is called only when the
    bot opted in and its application id is known, so a bot without the flag never
    pays for it. A failure to list the names drops the link and never the refusal.
    ``cog`` may be None (the cog's static-style helpers are called that way in
    tests); there is then no application id and no link.
    """
    if not permission_grant_links_enabled():
        return None
    client_id = getattr(getattr(cog, "bot", None), "application_id", None)
    if not client_id:
        return None
    try:
        names = missing()
        if inspect.isawaitable(names):
            names = await names
    except Exception:
        logger.warning("Could not list missing permissions for a grant link", exc_info=True)
        return None
    return grant_permissions_url(guild, names, client_id)


async def _grant_notice(cog, guild: discord.Guild, title: str, body: str, missing) -> discord.ui.LayoutView:
    """``build_notice_layout(title, body)``, plus the grant sentence and link button
    when ``_grant_link`` finds one."""
    url = await _grant_link(cog, guild, missing)
    if url is None:
        return build_notice_layout(title, body)
    return build_notice_layout(title, with_grant_sentence(body), link_url=url)


def _validator_missing(validator, guild: discord.Guild, values: list):
    """The ``missing`` callable for a ``value_validator`` refusal: the validator's
    own ``missing_permissions`` (set by ``switch_on_validator`` and
    ``feature_enable_validator``), or nothing for a validator without one."""
    names_of = getattr(validator, "missing_permissions", None)
    if names_of is None:
        return lambda: ()
    return lambda: names_of(guild, values)


def _validator_title(validator, default: str) -> str:
    """The title of a ``value_validator`` refusal: the validator's own ``title``
    attribute when it is a non-empty str (2026-12-24, opt-in, the same pattern as
    ``missing_permissions``), else ``default``, the engine's title at that place."""
    title = getattr(validator, "title", None)
    if isinstance(title, str) and title:
        return title
    return default


async def clear_refusal(node: PanelNode, interaction: discord.Interaction,
                        guild: discord.Guild):
    """The node's clear gate (``PanelNode.clear_check``, 2026-12-24, opt-in): the view
    refusing this Clear, or None to let it write. Asked on every engine path that
    clears or removes, after the lock backstop and before the write; a node without
    the field is never asked. A raising check is not caught (as ``submit_check``)."""
    if node.clear_check is None:
        return None
    return await node.clear_check(interaction, guild.id)


async def upload_refusal(node: PanelNode, interaction: discord.Interaction,
                         guild: discord.Guild, parsed):
    """The node's upload check (``PanelNode.upload_check``, 2026-12-26, opt-in): the view
    refusing this upload, or None to let it save. Fails closed: only an answer of
    ``(True, ...)`` saves. A check that raises, or answers neither ``(ok, error_msg)`` nor
    ``(ok, error_msg, grant_url)``, refuses the upload; the exception's type is logged,
    never its text. A ``grant_url`` puts the grant sentence and the Grant permissions
    button on the refusal; one that is no such link is left off, the refusal stands."""
    if node.upload_check is None:
        return None
    stored = None
    if node.get_values is not None:
        try:
            stored = list(await node.get_values(guild.id))
        except Exception as exc:
            logger.warning("Stored value unreadable for the upload check of node=%s (%s)",
                           node.key, type(exc).__name__)
    try:
        answer = await node.upload_check(interaction, guild, parsed, stored)
        if isinstance(answer, tuple) and len(answer) == 3:
            ok, error, link = answer
        else:
            (ok, error), link = answer, None
    except Exception as exc:
        logger.error("Upload check failed for node=%s in guild %s (%s)",
                     node.key, guild.id, type(exc).__name__)
        return build_failure_notice_layout(
            "Upload failed",
            "The file could not be checked, so nothing was saved. Please try again in a moment.",
        )
    if ok is True:
        return None
    body = error or "The file did not pass validation."
    url = usable_grant_link(link)
    if url is None:
        if link is not None:
            logger.warning("Upload check of node=%s answered an unusable grant link (%s)",
                           node.key, type(link).__name__)
        return build_notice_layout("Invalid file", body)
    return build_notice_layout("Invalid file", with_grant_sentence(body), link_url=url)


class _InlinePickerPage:
    """The value picker drawn open on one menu page (``PanelNode.inline_pickers``).

    Each render of a menu (``_show_category_on_msg2`` / ``_show_menu``) owns one.
    ``open`` is ``(child_key, owner)`` for the picker drawn open, where ``owner``
    is the ``_show_select`` draw that opened it (its async ``() -> picker items``
    built from stored values), or None. On a menu without inline pickers ``open``
    stays None, so every redraw here is exactly the plain page.

    ``build_view(active_key=None, active_items=None)`` is the menu's own page
    builder; ``open_select(inter, child, edit)`` runs ``_show_select`` for a
    child with ``inline_host=self.host``.
    """

    def __init__(self, cog, menu, guild, session, build_view, open_select):
        self.cog = cog
        self.menu = menu
        self.guild = guild
        self.session = session
        self.build_view = build_view
        self.open_select = open_select
        self.open: tuple[str, Callable[[], Awaitable[list]]] | None = None

    def close(self) -> None:
        self.open = None

    async def host(self, child_key: str, items: list, owner, opening: bool) -> discord.ui.LayoutView:
        """The page for a ``_show_select`` draw. Its first draw (``opening``) makes
        it the open picker. A later draw from a picker that is no longer the open
        one (a save that finished after the admin picked another setting) draws
        the page with the picker open NOW instead, never the old one again."""
        if opening:
            self.open = (child_key, owner)
            return await self.build_view(child_key, items)
        if self.open is not None and self.open[1] is owner:
            return await self.build_view(child_key, items)
        return await self.current_page()

    def action_host(self, child_key: str):
        """``ActionContext.inline_host`` for the ``inline_action`` child
        ``child_key``: ``host`` with the key filled in, so the handler's items are
        drawn where a value picker would be."""
        async def _host(items: list, owner, opening: bool) -> discord.ui.LayoutView:
            return await self.host(child_key, items, owner, opening)
        return _host

    async def after_action(self, inter, child_key: str) -> None:
        """Called once an ``inline_action`` handler returned. If its section is
        not the open one (the handler failed before drawing; ``_show_action``
        already sent the notice), the page is redrawn closed, so the category
        dropdown stops showing a pick that opened nothing. Never raises."""
        if self.open is not None and self.open[0] == child_key:
            return
        try:
            if not inter.response.is_done():
                return
            self.open = None
            view = self.cog._rebind_session_view(self.session, await self.build_view())
            await self.cog._draw(inter.edit_original_response, view, session=self.session, interaction=inter)
        except Exception:
            logger.exception("Could not redraw %s after %s did not open", self.menu.key, child_key)

    async def current_page(self) -> discord.ui.LayoutView:
        """The page with the currently open picker (from stored values), or closed."""
        if self.open is not None:
            key, owner = self.open
            try:
                if not await self.cog._child_closed(self.menu, key, self.guild):
                    return await self.build_view(key, await owner())
            except Exception:
                logger.exception("Could not redraw the open inline picker %s", key)
            self.open = None
        return await self.build_view()

    async def try_open(self, inter, child_key: str, child, *, edit: bool = True) -> bool:
        """Draw ``child``'s picker open without a fresh pick (a redraw keeping it
        open, a single-picker menu opening). True when the page was drawn;
        False when it was not, and the caller draws the closed page. A picker
        that fails to draw is logged and left closed. On an interaction that
        was acknowledged before the call, a failure never drew anything (the
        draw is the last step of ``_show_select``), so the caller draws."""
        answered_before = inter.response.is_done()
        try:
            if not await self.cog._inline_picker_allowed(self.menu, child_key, child, inter, self.guild):
                return False
            await self.open_select(inter, child, edit)
            return True
        except Exception:
            logger.exception("Could not draw inline picker %s on %s", child_key, self.menu.key)
            if not answered_before and inter.response.is_done():
                return True
            self.open = None
            return False

    async def redraw(self, inter) -> None:
        """Redraw this page in place (a refusal, the toggle). An open picker stays
        open while it is still allowed and draws; otherwise the plain page. The
        press is acknowledged first (a no-op when the caller already did)."""
        await self.cog._ack(inter, f"{self.menu.key} page")
        if self.open is not None:
            key = self.open[0]
            child = self.menu.children.get(key)
            if child is not None and child.kind not in PICKER_KINDS:
                # An inline action's section: its owner rebuilds the items
                # (current_page closes it if it is locked now or cannot draw).
                page = await self.current_page()
                await self.cog._draw(inter.edit_original_response, self.cog._rebind_session_view(self.session, page), session=self.session, interaction=inter)
                return
            if child is not None and await self.try_open(inter, key, child):
                return
        self.open = None
        refreshed = await self.build_view()
        await self.cog._draw(inter.edit_original_response, self.cog._rebind_session_view(self.session, refreshed), session=self.session, interaction=inter)

    async def pick(self, inter, child) -> None:
        """A picker child picked from the category dropdown: draw it open. If it
        cannot be drawn, the closed page and a failure notice still answer."""
        try:
            await self.open_select(inter, child, True)
            return
        except Exception:
            logger.exception("Could not open inline picker %s on %s", child.key, self.menu.key)
        self.open = None
        view = self.cog._rebind_session_view(self.session, await self.build_view())
        if inter.response.is_done():
            await self.cog._draw(inter.edit_original_response, view, session=self.session, interaction=inter)
        else:
            await self.cog._draw(inter.response.edit_message, view, session=self.session, interaction=inter)
        await inter.followup.send(
            view=build_failure_notice_layout("Something went wrong", f"Could not open **{child.label}**."),
            ephemeral=True,
        )


class AdminCog(commands.Cog):
    """
    Administrative panel orchestrator.
    Uses Discord Components v2 LayoutViews with config-driven PanelNode trees.

    Multi-message pattern:
      Message 1 -navigation (main panel / category menus)
      Message 2 -settings (followup for leaf settings / sub-menus)
      Message 3 -notifications (ephemeral errors and lock messages)
    """

    AUTOSAVE_COOLDOWN = 2.0  # seconds between autosaves per (user, node_key)

    # -- Lifecycle & Setup -----------------------------------------------------

    def __init__(self, bot: commands.Bot):
        """Initialize the cog and the in-memory autosave cooldown registry."""
        # Fail at load time, naming every offender, if the panel config
        # carries authored text Discord would reject at render time - the
        # text gets rewritten in source, never truncated at runtime.
        validate_panel(MAIN_PANEL)
        self.bot = bot
        self._autosave_cooldowns: dict[tuple, float] = {}
        logger.info("AdminCog initialized")

    # -- Command Groups --------------------------------------------------------

    admin_group = app_commands.Group(
        name="admin",
        description="Admin commands for managing bot configuration",
    )

    def _invalidate_guild_caches(self, guild_id: int) -> None:
        """Invalidate per-guild caches after any settings change (bot-specific)."""
        invalidate_caches(guild_id)

    @staticmethod
    def _resolve_section(node: PanelNode, parent_node: PanelNode | None = None) -> str:
        """Best-effort section label for audit entries.

        A node's explicit ``audit_section`` wins. Otherwise top-level category
        nodes own the section name (e.g. "tictactoe"), falling back to the node's
        own key when no parent context is available.
        """
        if node.audit_section:
            return node.audit_section
        if parent_node is not None and parent_node.key:
            return parent_node.key
        return node.key

    async def _audit(
        self,
        interaction: discord.Interaction,
        guild_id: int,
        node: PanelNode,
        old_value: object,
        new_value: object,
        action: str,
        *,
        parent_node: PanelNode | None = None,
        section: str | None = None,
        key: str | None = None,
    ) -> None:
        """Persist an audit entry for a successful admin-driven mutation.

        Stored under the node's own key unless ``key`` names another (round J4: a bespoke
        screen that holds more than the setting its node is for). Ids are stored as text
        (``_ids_as_text``), whatever type the node's own save works with.

        A "set" or "clear" that left the stored value as it was records nothing, as on
        the dashboards (2026-12-28). A node with no ``get_values`` has no value to compare,
        so its entry is always written.

        Failures are swallowed: an audit-write failure must never block a
        user-visible save from appearing successful.
        """
        if (
            action in ("set", "clear")
            and old_value is not None
            and getattr(node, "get_values", None) is not None
            and _same_value(old_value, new_value)
        ):
            return
        try:
            if getattr(node, "kind", None) == "mentionable_select":
                # Roles by name and id; members by id only, never by name.
                old_value, new_value = (
                    mentionable_history(v, interaction.guild) for v in (old_value, new_value))
            await audit_log_entry(
                guild_id=int(guild_id),
                actor_id=int(interaction.user.id),
                actor_name=str(interaction.user),
                section=section or self._resolve_section(node, parent_node),
                key=key or node.key,
                old_value=_ids_as_text(old_value),
                new_value=_ids_as_text(new_value),
                action=action,
            )
        except Exception as e:
            logger.debug(f"Audit log write skipped for {node.key}: {e}")

    @staticmethod
    async def _resolve_async_description(node: PanelNode, guild: discord.Guild) -> str | None:
        """A node's live ``async_description`` (async (guild) -> str), or None.

        None falls back to the node's static description. Resolved on every render so
        the text reflects current state. Used by the category menu on message 2 and by
        paginated lists; ``_show_menu`` resolves its own.
        """
        if node.async_description is None:
            return None
        try:
            return await node.async_description(guild)
        except Exception:
            logger.exception("async_description failed for %s", node.key)
            return None

    @staticmethod
    async def _is_premium(guild_id: int) -> bool:
        """Whether the guild has premium (via the bot's bindings; canonical async)."""
        return await is_premium(guild_id)

    # -- Master Panel (Message 1 -Overview) ------------------------------------

    @admin_group.command(name="panel", description="Open the admin configuration panel")
    async def admin_panel(self, interaction: discord.Interaction):
        """Open the master admin panel (the entry point for the three-message flow).

        Sends Message 1 (the persistent overview) ephemerally, wires the setup-guide
        and details toggles, and registers a PanelSession that synchronizes the
        timeout across this message and any Message 2 followups spawned from it.
        Selecting a category from the overview dropdown delegates to
        `_show_category_on_msg2`, which sends Message 2 as a new followup.
        """
        if not interaction.guild:
            await interaction.response.send_message(
                view=build_notice_layout(
                    "Guild Required",
                    "This command can only be used in a server.",
                ),
                ephemeral=True,
            )
            return

        guild = interaction.guild
        admin_id = interaction.user.id

        # Resolve panel access tier. The panel is admin-only: "admin" or "none".
        panel_role = await resolve_panel_role(interaction.user, guild.id)
        if panel_role == "none":
            await interaction.response.send_message(
                view=build_notice_layout(
                    "Permission Denied",
                    "You do not have permission to use the admin panel. "
                    f"Requires **Manage Server** or {panel_access_role_phrase()}.",
                ),
                ephemeral=True,
            )
            return

        logger.info(
            f"Admin panel opened by {interaction.user} in guild {guild.id} "
            f"(role={panel_role})"
        )

        # Building the overview reads config for every panel node, which on a cold
        # cache can exceed Discord's 3s interaction window (error 10062 "Unknown
        # interaction"). Acknowledge immediately with a deferred ephemeral response,
        # then deliver the panel via edit_original_response below. Using the ORIGINAL
        # response (not a followup) keeps it the same message the refresh handlers
        # (e.g. on_main_select -> interaction.edit_original_response) already edit.
        await interaction.response.defer(ephemeral=True, thinking=True)

        # Fetch setup guide visibility state
        guide_state = {"hidden": bool(await get_setting("hide_setup_guide", guild.id, default=False))}

        # Config details toggle (compact by default, not persisted)
        details_state = {"expanded": False}

        # Shared session for synced timeout across both messages
        session = PanelSession(interaction)

        async def on_toggle_guide(toggle_interaction: discord.Interaction):
            if not self._check_cooldown(admin_id, "setup_guide_toggle", guild.id):
                await toggle_interaction.response.send_message(
                    "Please wait a moment before toggling again.",
                    ephemeral=True,
                )
                return

            # Answer the press before the write and the overview rebuild.
            await self._ack(toggle_interaction, "overview setup guide toggle")
            new_hidden = not guide_state["hidden"]
            guide_state["hidden"] = new_hidden

            await set_setting("hide_setup_guide", new_hidden, guild.id)

            layout = await _build_overview()
            await self._draw(toggle_interaction.edit_original_response, self._rebind_session_view(session, layout), session=session, interaction=toggle_interaction, screen="msg1")

        async def on_toggle_details(toggle_interaction: discord.Interaction):
            if not self._check_cooldown(admin_id, "details_toggle", guild.id):
                await toggle_interaction.response.send_message(
                    "Please wait a moment before toggling again.",
                    ephemeral=True,
                )
                return

            await self._ack(toggle_interaction, "overview details toggle")
            details_state["expanded"] = not details_state["expanded"]
            layout = await _build_overview()
            await self._draw(toggle_interaction.edit_original_response, self._rebind_session_view(session, layout), session=session, interaction=toggle_interaction, screen="msg1")

        async def on_main_select(sel_interaction: discord.Interaction, child_key: str):
            child = MAIN_PANEL.children.get(child_key)
            if not child:
                return

            # Lock check
            locked = await self._compute_locked_keys(MAIN_PANEL, guild.id)
            if child_key in locked:
                new_locked = await self._compute_locked_keys(MAIN_PANEL, guild.id)
                if child_key in new_locked:
                    reason = await self._lock_reason(MAIN_PANEL, child_key, guild.id)
                    notice = build_notice_layout("Setting Locked", reason)
                    # Answer first: the refusal redraws message 1 in place.
                    await self._ack(sel_interaction, f"{child_key} (locked)")
                    refreshed = await _build_overview()
                    await self._draw(sel_interaction.edit_original_response, self._rebind_session_view(session, refreshed), session=session, interaction=sel_interaction, screen="msg1")
                    await sel_interaction.followup.send(view=notice, ephemeral=True)
                    return

            # Pre-check gate: a flat panel exposes gated leaves (e.g. the
            # Manage-Server-only panel-access node) directly at the top level,
            # so the gate must run here too, not only inside menu navigation.
            if child.pre_check:
                denied_view = await child.pre_check(sel_interaction, guild.id)
                if denied_view is not None:
                    await self._ack(sel_interaction, f"{child_key} (pre_check)")
                    refreshed = await _build_overview()
                    await self._draw(sel_interaction.edit_original_response, self._rebind_session_view(session, refreshed), session=session, interaction=sel_interaction, screen="msg1")
                    await sel_interaction.followup.send(view=denied_view, ephemeral=True)
                    return

            # The new message 2 IS this click's answer (an ephemeral message, or
            # whatever an action node's own handler answers with), so it goes out
            # before the housekeeping below, which is Discord work on OTHER
            # messages: closing the previous message 2 and refreshing message 1.
            # Tracking is cleared now so the new message 2 is tracked cleanly.
            old_msg2 = session.msg2_message
            # The new message 2 starts with no picture; the old one keeps its own
            # tracker so its close below removes whatever picture it carries.
            old_msg2_picture = _take_msg2_picture(session)
            if old_msg2 is not None:
                session.clear_msg2()

            try:
                # Send the child as new message 2 (followup). Only a menu gets the
                # category renderer; a top-level leaf (role_select, option_select,
                # action, ...) must open its real editor - build_menu_view renders a
                # childless node as bare description text with no controls.
                if child.kind == "menu":
                    await self._show_category_on_msg2(
                        sel_interaction, child, guild, interaction, admin_id,
                        _build_overview, session,
                    )
                else:
                    await self._show_leaf_on_msg2(
                        sel_interaction, child, guild, interaction,
                        _build_overview, session,
                    )
            finally:
                # Auto-close the previous message 2.
                if old_msg2 is not None:
                    try:
                        await self._draw(
                            old_msg2.edit,
                            create_empty_layout("Setting closed. Use the overview above to continue."),
                            tracker=old_msg2_picture,
                        )
                    except Exception:
                        pass  # Message may have been deleted or interaction expired

                # Refresh overview on message 1 so the category Select resets.
                # Without this, Discord keeps the selection highlighted client-side
                # and re-picking the same category won't re-fire the interaction.
                try:
                    refreshed = await _build_overview()
                    await self._draw(interaction.edit_original_response, self._rebind_session_view(session, refreshed), session=session, interaction=interaction, screen="msg1")
                except Exception as e:
                    logger.debug(f"Could not refresh overview select state: {e}")

        async def _build_overview():
            deep_summary = await self._gather_deep_summaries(MAIN_PANEL, guild.id, guild)
            toggle_states = await self._gather_toggle_states(MAIN_PANEL, guild.id)
            locked = await self._compute_locked_keys(MAIN_PANEL, guild.id)

            # Preamble (Setup Guide) is wrapped in a readonly_container by build_overview_view;
            # pass the bare TextDisplay items so the engine can apply the accent color.
            preamble = None
            if not guide_state["hidden"]:
                preamble = [discord.ui.TextDisplay(SETUP_GUIDE_TEXT)]

            guide_btn = discord.ui.Button(
                label="Show Setup Guide" if guide_state["hidden"] else "Hide Setup Guide",
                style=discord.ButtonStyle.secondary,
                custom_id=cid("dash", "toggle_guide"),
            )
            guide_btn.callback = on_toggle_guide

            details_btn = discord.ui.Button(
                label="Hide Config Details" if details_state["expanded"] else "Show Config Details",
                style=discord.ButtonStyle.secondary,
                custom_id=cid("dash", "toggle_details"),
            )
            details_btn.callback = on_toggle_details

            layout = build_overview_view(
                MAIN_PANEL, deep_summary, toggle_states, locked,
                on_main_select,
                preamble_items=preamble,
                extra_buttons=[guide_btn, details_btn],
                compact=not details_state["expanded"],
                footer_text=OVERVIEW_FOOTER or None,
                is_premium=await self._is_premium(guild.id),
                # Features stopped by a missing permission (bots with a
                # permission manifest and incidents only; None otherwise).
                attention_text=await needs_attention_text(guild),
            )
            session.register_view(layout)
            return layout

        layout = await _build_overview()
        # Deferred above, so edit the original (thinking) response into the panel
        # instead of send_message. This is the message edit_original_response targets.
        await self._draw(interaction.edit_original_response, layout, session=session, interaction=interaction, screen="msg1")
        session.touch()

    # -- Category Menu on Message 2 --------------------------------------------

    async def _show_category_on_msg2(
        self,
        sel_interaction: discord.Interaction,
        category_node: PanelNode,
        guild: discord.Guild,
        original_interaction: discord.Interaction,
        admin_id: int,
        build_overview: Callable[[], Awaitable[discord.ui.LayoutView]],
        session: PanelSession,
    ) -> None:
        """Send a new message 2 (followup) showing a category menu."""

        # The page's lock, summaries and locked keys are read once per draw, below the
        # single-picker opening (round F1, 2026-12-23; that opening draws its own page).
        _current_locked: list = [set()]

        toggle_state = None
        if category_node.toggle_get:
            toggle_state = await category_node.toggle_get(guild.id)

        # -- refresh_nav: update the overview on message 1 after saves --
        async def refresh_nav():
            try:
                new_view = await build_overview()
                await self._draw(original_interaction.edit_original_response, self._rebind_session_view(session, new_view), session=session, interaction=original_interaction, screen="msg1")
            except Exception as e:
                logger.debug(f"Could not refresh overview after save: {e}")

        async def _build_category_view(active_key: str | None = None, active_items: list | None = None):
            # Round F1 (2026-12-23): the lock is read once for the whole draw.
            lock_page = await self._lock_page(category_node, guild)
            new_summary = await self._gather_summaries(category_node, guild.id, skip=lock_page.hidden)
            new_locked = await self._compute_locked_keys(category_node, guild.id, lock_page=lock_page)
            _current_locked[0] = new_locked
            new_toggle = await category_node.toggle_get(guild.id) if category_node.toggle_get else None
            return build_menu_view(
                category_node, new_summary, on_child_select, on_back, new_locked,
                toggle_state=new_toggle,
                on_toggle=on_toggle if category_node.toggle_set else None,
                back_label="Done",
                guild_id=guild.id,
                guild=guild,
                is_premium=await self._is_premium(guild.id),
                description_override=await self._resolve_async_description(category_node, guild),
                **await self._permission_note(category_node, guild, new_toggle, lock_page=lock_page),
                active_key=active_key,
                active_items=active_items,
            )

        async def _open_select(inter: discord.Interaction, child: PanelNode, edit: bool):
            await self._show_select(
                inter, child, guild, category_node, None, edit, "Back", refresh_nav, session,
                inline_host=inline_page.host,
            )

        # The value picker drawn open on this page (inline_pickers menus only;
        # on any other menu nothing is ever open and redraws are the plain page).
        inline_page = _InlinePickerPage(
            self, category_node, guild, session, _build_category_view, _open_select,
        )
        _redraw_category = inline_page.redraw

        async def on_child_select(child_interaction: discord.Interaction, child_key: str):
            child = category_node.children.get(child_key)
            if not child:
                return

            # Answer first when every outcome redraws this message in place. A
            # text box or an action answers the press itself, so those stay
            # un-answered here (a refusal below still answers first, in redraw).
            if child.kind not in _ANSWERS_ITSELF_KINDS:
                await self._ack(child_interaction, child_key)

            # Round F1 (2026-12-23, opt-in): a child hidden while its feature is off,
            # picked from a page drawn before it was switched off, is refused like a
            # locked one (redraw, then the lock's words).
            hidden_reason = await self._hidden_pick_reason(category_node, child_key, guild)
            if hidden_reason is not None:
                await self._ack(child_interaction, f"{child_key} (hidden)")
                await _redraw_category(child_interaction)
                await child_interaction.followup.send(
                    view=build_notice_layout(LOCKED_TITLE, hidden_reason), ephemeral=True,
                )
                return

            # Lock check (both outcomes redraw this page, so answer first)
            if child_key in _current_locked[0]:
                await self._ack(child_interaction, f"{child_key} (locked)")
                new_locked = await self._compute_locked_keys(category_node, guild.id)
                if child_key in new_locked:
                    reason = await self._lock_reason(category_node, child_key, guild.id)
                    notice = build_notice_layout("Setting Locked", reason)
                    await _redraw_category(child_interaction)
                    await child_interaction.followup.send(view=notice, ephemeral=True)
                    return
                else:
                    _current_locked[0] = new_locked
                    await _redraw_category(child_interaction)
                    return

            # Pre-check gate
            if child.pre_check:
                denied_view = await child.pre_check(child_interaction, guild.id)
                if denied_view is not None:
                    await _redraw_category(child_interaction)
                    await child_interaction.followup.send(view=denied_view, ephemeral=True)
                    return

            # Inline pickers: a picker child opens on this page, below the dropdown.
            if category_node.inline_pickers and child.kind in PICKER_KINDS:
                await inline_page.pick(child_interaction, child)
                return
            # Inline actions: an action child that opts in draws its own section
            # on this page (same parent chain as navigating into it below).
            if category_node.inline_pickers and child.kind == "action" and child.inline_action:
                await self._show_action(
                    child_interaction, child, guild, category_node, None, True, "Back",
                    refresh_nav, session, inline_host=inline_page.action_host(child_key),
                )
                await inline_page.after_action(child_interaction, child_key)
                return
            # Anything else leaves this page (or opens a modal over it), so no
            # picker is open when the admin comes back.
            inline_page.close()

            # Modal input children -handle inline on message 2
            if child.kind == "modal_input":
                await self._handle_inline_modal(
                    child_interaction, child, category_node, guild,
                    rebuild=_build_category_view,
                    refresh_parent=refresh_nav, session=session,
                )
            else:
                # Navigate within message 2 (edit in-place)
                await self._navigate_to(
                    child_interaction, child, guild,
                    parent_node=category_node,
                    edit=True,
                    refresh_parent=refresh_nav,
                    session=session,
                )

        async def on_back(back_interaction: discord.Interaction):
            # Dismiss message 2
            session.clear_msg2()
            await self._draw(
                back_interaction.response.edit_message,
                create_empty_layout(
                    "Setting closed. Use the overview above to continue."
                ),
                session=session, interaction=back_interaction,
            )

        async def on_toggle(toggle_interaction: discord.Interaction):
            if not self._check_cooldown(toggle_interaction.user.id, category_node.key, guild.id):
                await toggle_interaction.response.send_message(
                    "Please wait a moment before toggling again.", ephemeral=True,
                )
                return
            # Answer first: the write and the bot's toggle callback may be slow.
            await self._ack(toggle_interaction, f"{category_node.key} toggle")
            current = await category_node.toggle_get(guild.id)
            refusal = await self._toggle_refusal(category_node, guild, not current)
            if refusal is not None:
                await toggle_interaction.followup.send(view=refusal, ephemeral=True)
                return
            success = await category_node.toggle_set(guild.id, not current)
            if success:
                self._invalidate_guild_caches(guild.id)
                if current:
                    # Switched off: a feature's runtime incident closes with it.
                    await clear_node_incident(category_node, guild)
                callback_failed = await self._run_toggle_callback(category_node, guild, not current)
                action = "disabled" if current else "enabled"
                logger.info(f"Admin {toggle_interaction.user} {action} {category_node.key} in guild {guild.id}")
                await self._audit(
                    toggle_interaction, guild.id, category_node,
                    old_value=bool(current), new_value=not current,
                    action="toggle", section=category_node.key,
                )
                await _redraw_category(toggle_interaction)
                if callback_failed:
                    await self._send_toggle_callback_failure(toggle_interaction, category_node, not current)
                await refresh_nav()
            else:
                await toggle_interaction.followup.send(
                    view=build_notice_layout(
                        "Failed to update",
                        f"Could not update **{category_node.label}**.",
                    ),
                    ephemeral=True,
                )

        # An inline_pickers menu whose only child is a picker opens with it shown.
        # If its picker cannot be drawn the plain page below is sent instead.
        single = self._single_inline_picker(category_node)
        if single is not None and await inline_page.try_open(
            sel_interaction, single[0], single[1], edit=False,
        ):
            # Sent as the new message 2, like the plain page below.
            try:
                session.set_msg2(
                    session.last_registered_view,
                    await sel_interaction.original_response(),
                )
            except discord.HTTPException as http_exc:
                logger.debug(f"Could not track category msg2: {http_exc}")
            return

        lock_page = await self._lock_page(category_node, guild)
        summary_map = await self._gather_summaries(category_node, guild.id, skip=lock_page.hidden)
        locked_keys = await self._compute_locked_keys(category_node, guild.id, lock_page=lock_page)
        _current_locked[0] = locked_keys
        layout = build_menu_view(
            category_node, summary_map, on_child_select, on_back, locked_keys,
            toggle_state=toggle_state,
            on_toggle=on_toggle if category_node.toggle_set else None,
            back_label="Done",
            guild_id=guild.id,
            guild=guild,
            is_premium=await self._is_premium(guild.id),
            description_override=await self._resolve_async_description(category_node, guild),
            **await self._permission_note(category_node, guild, toggle_state, lock_page=lock_page),
        )
        # Send as new followup (message 2)
        session.register_view(layout)
        self._log_answer_time(sel_interaction, f"{category_node.key} (message 2)")
        await self._draw(
            sel_interaction.response.send_message, layout,
            session=session, interaction=sel_interaction, new_message=True, ephemeral=True,
        )
        session.set_msg2(layout, await sel_interaction.original_response())

    # -- Top-level leaf on Message 2 --------------------------------------------

    async def _show_leaf_on_msg2(
        self,
        sel_interaction: discord.Interaction,
        leaf_node: PanelNode,
        guild: discord.Guild,
        original_interaction: discord.Interaction,
        build_overview: Callable[[], Awaitable[discord.ui.LayoutView]],
        session: PanelSession,
    ) -> None:
        """Send a new message 2 (followup) showing a top-level leaf's editor.

        A flat panel (ADMIN_PANEL_STANDARD §1) places editable leaves directly
        under the root; those go through the same kind dispatch as menu
        children (`_navigate_to`) so a role_select opens its role picker, an
        option_select its checklist, an action its handler - never the
        category-menu renderer, which shows a childless node as description
        text with no controls.
        """
        async def refresh_nav():
            try:
                new_view = await build_overview()
                await self._draw(original_interaction.edit_original_response, self._rebind_session_view(session, new_view), session=session, interaction=original_interaction, screen="msg1")
            except Exception as e:
                logger.debug(f"Could not refresh overview after save: {e}")

        await self._navigate_to(
            sel_interaction, leaf_node, guild,
            parent_node=None,
            edit=False,
            refresh_parent=refresh_nav,
            session=session,
        )
        # Track message 2 like the category path so the next front-screen pick
        # auto-closes this editor. _navigate_to registered the layout it built.
        try:
            session.set_msg2(
                session.last_registered_view,
                await sel_interaction.original_response(),
            )
        except discord.HTTPException as http_exc:
            logger.debug(f"Could not track leaf msg2: {http_exc}")

    # -- Generic PanelNode Navigator (Message 2) --------------------------------

    async def _navigate_to(
        self,
        interaction: discord.Interaction,
        node: PanelNode,
        guild: discord.Guild,
        *,
        parent_node: PanelNode | None = None,
        grandparent_node: PanelNode | None = None,
        edit: bool = False,
        refresh_parent: Callable[[], Awaitable[None]] | None = None,
        session: PanelSession | None = None,
    ) -> None:
        """Generic navigation for PanelNode trees -renders on message 2.

        When edit=False (default): sends a new followup message (message 2).
        When edit=True: edits the current message 2 in-place (sub-navigation).

        grandparent_node tracks the parent's parent so back-navigation preserves
        the full chain (e.g. leaf -> sub-menu -> category root).
        """
        # §1 nav table: menu root of msg2 uses "Done" (secondary); leaf editors
        # with a parent use "Back". A leaf editor with no parent is the rare
        # "outside the dashboard flow" case and uses "Close".
        if parent_node is None:
            back_label = "Done" if node.kind == "menu" else "Close"
        else:
            back_label = "Back"

        if node.kind == "menu":
            await self._show_menu(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind in PICKER_KINDS:
            await self._show_select(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "modal_input":
            await self._show_modal_trigger(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "dual_modal_input":
            await self._show_dual_modal_trigger(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "file_upload":
            await self._show_file_upload(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "dict_editor":
            await self._show_dict_editor(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "paginated_list":
            await self._show_paginated_list(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "grouped_paginated_select":
            await self._show_grouped_paginated_select(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

        elif node.kind == "action":
            await self._show_action(interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session)

    # -- Action nodes (bot-specific flows behind one extension hook) ------------

    async def _show_action(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
        *, inline_host: Callable[..., Awaitable[discord.ui.LayoutView]] | None = None,
    ):
        """Dispatch an ``action``-kind node to its bot-specific handler.

        ``inline_host`` (an ``inline_pickers`` menu passes it for an
        ``inline_action`` child, see ``_InlinePickerPage.action_host``) reaches the
        handler as ``ctx.inline_host``; None everywhere else.


        ``action`` is the single extension point: any interactive flow that doesn't
        fit the generic (guild_id, values) leaf contract (premium activation, bulk
        reset/delete, bespoke multi-step editors) lives in a per-bot module and is
        attached to a node as ``on_run``. The engine just builds the ActionContext
        and hands off - it never needs to know what the handler does.

        Handler contract:  async def on_run(cog, interaction, guild, ctx: ActionContext)
        """
        if node.on_run is None:
            logger.warning(f"action node {node.key!r} has no on_run handler")
            return
        ctx = ActionContext(
            session=session,
            parent_node=parent_node,
            grandparent_node=grandparent_node,
            edit=edit,
            refresh_parent=refresh_parent,
            is_premium=await self._is_premium(guild.id),
            back_label=back_label,
            inline_host=inline_host,
        )
        action_session = _ACTION_SESSION.set(session)
        try:
            await node.on_run(self, interaction, guild, ctx)
        except Exception:
            logger.exception("action handler failed for %s", node.key)
            try:
                notice = build_failure_notice_layout("Something went wrong", f"Could not open **{node.label}**.")
                if interaction.response.is_done():
                    await interaction.followup.send(view=notice, ephemeral=True)
                else:
                    await interaction.response.send_message(view=notice, ephemeral=True)
            except Exception:
                logger.exception("failed to send action failure notice for %s", node.key)
        finally:
            _ACTION_SESSION.reset(action_session)

    # -- Node Kind Handlers ----------------------------------------------------
    # -- Menu nodes (on message 2, e.g. counting_roles sub-menu) ---------------

    async def _show_menu(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a menu PanelNode on message 2.

        Builds the menu view with current child summaries and lock state,
        wires the dropdown to navigate into children (or open inline modals
        for modal_input children), and supports an optional category-level
        feature toggle. Inline edits refresh both this view and the parent
        overview via `refresh_parent`.
        """
        # The page's lock, summaries and locked keys are read once per draw, below the
        # single-picker opening (round F1, 2026-12-23; that opening draws its own page).
        _current_locked: list = [set()]

        toggle_state = None
        if node.toggle_get:
            toggle_state = await node.toggle_get(guild.id)

        breadcrumb = " > ".join(
            n.label for n in (grandparent_node, parent_node, node) if n is not None
        ) if parent_node is not None else None

        async def _resolve_menu_description():
            """Live description for this menu when the node defines an
            ``async_description`` (async (guild) -> str). Returns None to fall
            back to the node's static description / description_builder inside
            build_menu_view. Re-resolved on every (re)render so the summary
            reflects current state."""
            if node.async_description is None:
                return None
            try:
                return await node.async_description(guild)
            except Exception:
                logger.exception("async_description failed for %s", node.key)
                return None

        async def _build_current_view(active_key: str | None = None, active_items: list | None = None):
            # Round F1 (2026-12-23): the lock is read once for the whole draw.
            lock_page = await self._lock_page(node, guild)
            new_summary = await self._gather_summaries(node, guild.id, skip=lock_page.hidden)
            new_locked = await self._compute_locked_keys(node, guild.id, lock_page=lock_page)
            _current_locked[0] = new_locked
            new_toggle = await node.toggle_get(guild.id) if node.toggle_get else None
            return build_menu_view(
                node, new_summary, on_select, on_cancel, new_locked,
                toggle_state=new_toggle, on_toggle=on_toggle if node.toggle_set else None,
                back_label=back_label,
                guild_id=guild.id,
                guild=guild,
                is_premium=await self._is_premium(guild.id),
                breadcrumb=breadcrumb,
                description_override=await _resolve_menu_description(),
                **await self._permission_note(node, guild, new_toggle, lock_page=lock_page),
                active_key=active_key,
                active_items=active_items,
            )

        async def _open_select(inter: discord.Interaction, child: PanelNode, edit: bool):
            # Same parent chain as navigating into the child (_navigate_to below).
            await self._show_select(
                inter, child, guild, node, parent_node, edit, "Back", refresh_parent, session,
                inline_host=inline_page.host,
            )

        # The value picker drawn open on this page (inline_pickers menus only;
        # on any other menu nothing is ever open and redraws are the plain page).
        inline_page = _InlinePickerPage(
            self, node, guild, session, _build_current_view, _open_select,
        )
        _redraw_menu = inline_page.redraw

        async def on_select(sel_interaction: discord.Interaction, child_key: str):
            child = node.children.get(child_key)
            if not child:
                return

            # Answer first when every outcome redraws this message in place (see
            # on_child_select in _show_category_on_msg2).
            if child.kind not in _ANSWERS_ITSELF_KINDS:
                await self._ack(sel_interaction, child_key)

            # Round F1 (2026-12-23, opt-in): a child hidden while its feature is off,
            # picked from a page drawn before it was switched off, is refused like a
            # locked one (redraw, then the lock's words).
            hidden_reason = await self._hidden_pick_reason(node, child_key, guild)
            if hidden_reason is not None:
                await self._ack(sel_interaction, f"{child_key} (hidden)")
                await _redraw_menu(sel_interaction)
                await sel_interaction.followup.send(
                    view=build_notice_layout(LOCKED_TITLE, hidden_reason), ephemeral=True,
                )
                return

            # Lock check (both outcomes redraw this page, so answer first)
            if child_key in _current_locked[0]:
                await self._ack(sel_interaction, f"{child_key} (locked)")
                new_locked = await self._compute_locked_keys(node, guild.id)
                if child_key in new_locked:
                    reason = await self._lock_reason(node, child_key, guild.id)
                    notice = build_notice_layout("Setting Locked", reason)
                    await _redraw_menu(sel_interaction)
                    await sel_interaction.followup.send(view=notice, ephemeral=True)
                    return
                else:
                    _current_locked[0] = new_locked
                    await _redraw_menu(sel_interaction)
                    return

            # Pre-check gate
            if child.pre_check:
                denied_view = await child.pre_check(sel_interaction, guild.id)
                if denied_view is not None:
                    await _redraw_menu(sel_interaction)
                    await sel_interaction.followup.send(view=denied_view, ephemeral=True)
                    return

            # Inline pickers: a picker child opens on this page, below the dropdown.
            if node.inline_pickers and child.kind in PICKER_KINDS:
                await inline_page.pick(sel_interaction, child)
                return
            # Inline actions: an action child that opts in draws its own section
            # on this page (same parent chain as navigating into it below).
            if node.inline_pickers and child.kind == "action" and child.inline_action:
                await self._show_action(
                    sel_interaction, child, guild, node, parent_node, True, "Back",
                    refresh_parent, session, inline_host=inline_page.action_host(child_key),
                )
                await inline_page.after_action(sel_interaction, child_key)
                return
            # Anything else leaves this page (or opens a modal over it), so no
            # picker is open when the admin comes back.
            inline_page.close()

            # Modal input children handled inline from menu
            if child.kind == "modal_input":
                await self._handle_inline_modal(
                    sel_interaction, child, node, guild,
                    rebuild=_build_current_view,
                    refresh_parent=refresh_parent, session=session,
                )
            else:
                # Navigate within message 2 (edit=True)
                # Current parent_node becomes grandparent for the child
                await self._navigate_to(
                    sel_interaction, child, guild,
                    parent_node=node, grandparent_node=parent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )

        async def on_cancel(cancel_interaction: discord.Interaction):
            if parent_node:
                await self._ack_navigation(cancel_interaction, parent_node)
                await self._navigate_to(
                    cancel_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    cancel_interaction.response.edit_message,
                    create_empty_layout(
                        "Setting closed. Use the overview above to continue."
                    ),
                    session=session, interaction=cancel_interaction,
                )

        async def on_toggle(toggle_interaction: discord.Interaction):
            if not self._check_cooldown(toggle_interaction.user.id, node.key, guild.id):
                await toggle_interaction.response.send_message(
                    "Please wait a moment before toggling again.", ephemeral=True,
                )
                return
            # Answer first: the write and the bot's toggle callback may be slow.
            await self._ack(toggle_interaction, f"{node.key} toggle")
            current = await node.toggle_get(guild.id)
            refusal = await self._toggle_refusal(node, guild, not current)
            if refusal is not None:
                await toggle_interaction.followup.send(view=refusal, ephemeral=True)
                return
            success = await node.toggle_set(guild.id, not current)
            if success:
                self._invalidate_guild_caches(guild.id)
                if current:
                    # Switched off: a feature's runtime incident closes with it.
                    await clear_node_incident(node, guild)
                callback_failed = await self._run_toggle_callback(node, guild, not current)
                action = "disabled" if current else "enabled"
                logger.info(f"Admin {toggle_interaction.user} {action} {node.key} in guild {guild.id}")
                await self._audit(
                    toggle_interaction, guild.id, node,
                    old_value=bool(current), new_value=not current,
                    action="toggle", parent_node=parent_node,
                )
                await _redraw_menu(toggle_interaction)
                if callback_failed:
                    await self._send_toggle_callback_failure(toggle_interaction, node, not current)
                if refresh_parent:
                    await refresh_parent()
            else:
                await toggle_interaction.followup.send(
                    view=build_notice_layout(
                        "Failed to update",
                        f"Could not update **{node.label}**.",
                    ),
                    ephemeral=True,
                )

        # An inline_pickers menu whose only child is a picker opens with it shown.
        # If its picker cannot be drawn the plain page below is drawn instead.
        single = self._single_inline_picker(node)
        if single is not None and await inline_page.try_open(
            interaction, single[0], single[1], edit=edit,
        ):
            return

        lock_page = await self._lock_page(node, guild)
        summary_map = await self._gather_summaries(node, guild.id, skip=lock_page.hidden)
        locked_keys = await self._compute_locked_keys(node, guild.id, lock_page=lock_page)
        _current_locked[0] = locked_keys
        layout = build_menu_view(
            node, summary_map, on_select, on_cancel, locked_keys,
            toggle_state=toggle_state,
            on_toggle=on_toggle if node.toggle_set else None,
            back_label=back_label,
            guild_id=guild.id,
            guild=guild,
            is_premium=await self._is_premium(guild.id),
            breadcrumb=breadcrumb,
            description_override=await _resolve_menu_description(),
            **await self._permission_note(node, guild, toggle_state, lock_page=lock_page),
        )
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Inline pickers (PanelNode.inline_pickers menus) -------------------------
    # Both menu renderers (_show_category_on_msg2 and _show_menu) draw a picked
    # picker child on their own page through _show_select(inline_host=...). These
    # two helpers decide when a picker may be drawn open WITHOUT a fresh pick:
    # a single-picker menu opening, and an open picker kept across a redraw.

    @staticmethod
    def _single_inline_picker(menu: PanelNode) -> tuple[str, PanelNode] | None:
        """``(key, child)`` when ``menu`` opts into inline pickers and its only
        child is a picker, so the page opens with that picker shown; else None."""
        if not menu.inline_pickers or len(menu.children) != 1:
            return None
        key, child = next(iter(menu.children.items()))
        if child.kind not in PICKER_KINDS:
            return None
        return key, child

    async def _inline_picker_allowed(
        self,
        menu: PanelNode,
        child_key: str,
        child: PanelNode,
        interaction: discord.Interaction,
        guild: discord.Guild,
    ) -> bool:
        """Whether ``child`` may be drawn open on ``menu`` without a fresh pick.

        The same gates a pick passes: the menu opts in, the child is a picker,
        it is not locked, and its pre_check (if any) allows it. A child that
        fails any of them is simply drawn closed - no notice, since the admin
        did not ask for it this time.
        """
        if not menu.inline_pickers or child.kind not in PICKER_KINDS:
            return False
        if await self._child_closed(menu, child_key, guild):
            return False
        if child.pre_check is not None and await child.pre_check(interaction, guild.id) is not None:
            return False
        return True

    # -- Select nodes (on message 2) -------------------------------------------

    async def _show_select(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
        *, inline_host: Callable[..., Awaitable[discord.ui.LayoutView]] | None = None,
    ):
        """Render a select PanelNode on message 2.

        Handles the ``PICKER_KINDS`` via a
        single auto-saving select component. Enforces premium gating
        (`premium_values`, `premium_max_values`) and runs the per-node
        Discord permission checks declared on `node.required_channel_perms`
        and `node.requires_role_manage` before persisting.

        ``inline_host`` (an ``inline_pickers`` menu passes it, see
        ``_InlinePickerPage.host``) is an async
        ``(node_key, picker_items, owner, opening) -> LayoutView`` that draws the
        host menu page with this picker open below its category dropdown.
        ``owner`` identifies this draw and rebuilds its items from stored values;
        ``opening`` is True only on the first draw. With it, every draw and
        redraw (first draw, save, refusal, clear, create) is that page instead
        of the separate picker screen; the save, clear and create paths
        themselves are the same code in both modes.
        """
        current_values = list(await node.get_values(guild.id)) if node.get_values else []
        premium = await self._is_premium(guild.id)

        def _saver(drawn: list):
            """``on_save`` for a select drawn with these values."""
            if not node.merge_picks:
                return on_save

            async def _save(save_interaction: discord.Interaction, values: list):
                await on_save(save_interaction, values, list(drawn))
            return _save

        def _block(values: list, select_nonce: Optional[str] = None) -> list:
            return build_select_block(
                node, values, guild, _saver(values), on_clear=on_clear_fn,
                is_premium=premium, on_create=on_create_fn, create_label=_create_label,
                select_nonce=select_nonce,
            )

        async def _stored_block() -> list:
            """This picker's items from stored values (the inline host redraws
            it this way while it is the open one)."""
            return _block(list(await node.get_values(guild.id)) if node.get_values else [])

        async def _render(
            values: list, select_nonce: Optional[str] = None, *, opening: bool = False,
        ) -> discord.ui.LayoutView:
            """The editor drawn with ``values``: the separate picker screen, or in
            inline mode the host menu page with this picker open. The host
            re-gathers its summaries, locks and toggle on every call, so the
            summary line follows a save."""
            if inline_host is None:
                return build_select_view(
                    node, values, guild, _saver(values), on_back, on_clear_fn, back_label,
                    is_premium=premium, on_create=on_create_fn, create_label=_create_label,
                    select_nonce=select_nonce,
                )
            return await inline_host(node.key, _block(values, select_nonce), _stored_block, opening)

        async def on_save(save_interaction: discord.Interaction, values: list,
                          drawn: Optional[list] = None):
            if not self._check_cooldown(save_interaction.user.id, node.key, guild.id):
                await save_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                    ephemeral=True,
                )
                return

            await save_interaction.response.defer(ephemeral=True)
            merged_with: Optional[list] = None
            if drawn is not None and node.get_values:  # PanelNode.merge_picks
                merged_with = list(await node.get_values(guild.id))
                values = merged_picks(values, drawn, merged_with)

            async def _refuse(notice_view) -> None:
                """Send the refusal AND redraw the editor on its stored values.

                Discord keeps a select's last pick highlighted until the message is
                edited, so without the redraw a refused choice stays selected and the
                admin has to pick something else before they can pick the right thing
                again (owner finding, 2026-08-22). Rebuilt from what is actually saved,
                never from the refused values.
                """
                await save_interaction.followup.send(view=notice_view, ephemeral=True)
                try:
                    stored = list(await node.get_values(guild.id)) if node.get_values else []
                    # Same values as before the pick, so the select must carry a new
                    # custom id or the client keeps the rejected choice highlighted
                    # (seen live 2026-08-22: the card re-rendered, the pick did not).
                    redraw = await _render(stored, select_nonce=uuid.uuid4().hex[:8])
                    await self._draw(
                        save_interaction.edit_original_response,
                        self._rebind_session_view(session, redraw),
                        session=session, interaction=save_interaction,
                    )
                except discord.HTTPException as http_exc:
                    logger.warning("Could not redraw select view after refusal: %s", http_exc)

            # The node's own gate (Panel Access Roles: Manage Server) holds at save
            # time too, not only when the node was opened.
            if node.pre_check:
                denied_view = await node.pre_check(save_interaction, guild.id)
                if denied_view is not None:
                    await _refuse(denied_view)
                    return

            # Round E1 (2026-12-22, opt-in): a setting its menu's ``permission_lock``
            # covers is refused while the master switch is off (a screen opened before
            # the switch went off). Nothing is read for a menu without the field.
            # Round E3: never a reduction (an option saved Off, fewer picks), so a
            # setting saved earlier can always be taken back.
            locked_view = await lock_save_refusal(node, parent_node, guild, list(values))
            if locked_view is not None:
                await _refuse(locked_view)
                return

            # Premium value check
            if node.premium_values and not await self._is_premium(guild.id):
                blocked = [v for v in values if str(v) in node.premium_values]
                if blocked:
                    notice = build_premium_layout(
                        "Premium Required",
                        "This option requires a **Premium** subscription.\n\n"
                        "Use `/premium status` to learn more about upgrading.",
                    )
                    await _refuse(notice)
                    return

            # Channel count check for non-premium
            if node.kind == "channel_select" and node.premium_max_values is not None:
                if not await self._is_premium(guild.id) and len(values) > node.max_values:
                    notice = build_premium_layout(
                        "Premium Required",
                        f"Free servers can select up to **{node.max_values}** channel(s).\n"
                        f"Upgrade to **Premium** to select up to **{node.premium_max_values}**.\n\n"
                        "Use `/premium status` to learn more about upgrading.",
                    )
                    await _refuse(notice)
                    return

            # A picker that names its manifest setting is checked through the bot's
            # permission manifest, only for that setting; the node's own declared
            # perms below are then not read.
            _feature_save = save_feature(node, parent_node)
            if _feature_save is not None:
                refusal = await feature_save_refusal(self, node, _feature_save, guild, values)
                if refusal is not None:
                    await _refuse(refusal)
                    return

            # An on/off option naming the manifest switch it saves: going on is checked
            # for every feature that switch starts (``PanelNode.permission_switch``).
            _switch_path = switch_path(node)
            if _switch_path is not None:
                refusal = await switch_path_refusal(self, node, guild, values)
                if refusal is not None:
                    await _refuse(refusal)
                    return

            # Permission pre-check (perms declared on the node itself)
            if node.kind == "channel_select" and values and _feature_save is None:
                for cid in values:
                    ok, err = check_channel_permissions(node, guild, int(cid))
                    if not ok:
                        await _refuse(await _grant_notice(
                            self, guild, "Permission Issue", err,
                            lambda: channel_missing_permissions(node, guild, int(cid)),
                        ))
                        return
            elif node.kind == "role_select" and values and _feature_save is None:
                for rid in values:
                    ok, err = check_role_permissions(node, guild, int(rid))
                    if not ok:
                        await _refuse(await _grant_notice(
                            self, guild, "Permission Issue", err,
                            lambda: role_missing_permissions(node, guild, int(rid)),
                        ))
                        return

            # Two admins who each take out a different pick must not empty a list only Clear
            # may empty (an empty list can mean "everything").
            if merged_with is not None and len(values) < node.min_values:
                await _refuse(build_notice_layout(
                    "Not Saved",
                    f"**{node.label}** was changed by somebody else in the meantime, or could "
                    "not be read, and this would leave it empty. Nothing was saved. Press Clear "
                    "to empty it.",
                ))
                return

            # Value-level validation against live guild state (e.g. channel-in-category).
            if node.value_validator and values:
                err = await node.value_validator(guild, values)
                if err:
                    await _refuse(await _grant_notice(
                        self, guild, _validator_title(node.value_validator, "Invalid Selection"), err,
                        _validator_missing(node.value_validator, guild, values),
                    ))
                    return

            old_vals = merged_with if merged_with is not None else (
                list(await node.get_values(guild.id)) if node.get_values else [])
            try:
                success = await (
                    node.set_values(guild.id, values) if merged_with is None
                    else node.set_values(guild.id, values, merged_with))
            except Exception as save_exc:
                logger.exception("Select save failed for node=%s", node.key)
                await _refuse(build_failure_notice_layout(
                    "Failed to save",
                    f"Could not save **{node.label}**.",
                ))
                return
            if success:
                self._invalidate_guild_caches(guild.id)
                if _feature_save is not None:
                    # A switch saved off closes the runtime incidents of the features
                    # it switched off; a changed role closes its features' incidents.
                    await feature_after_save(node, guild, values, parent_node, before=old_vals)
                if _switch_path is not None:
                    await switch_path_after_save(node, guild, values)
                logger.info(f"Admin {save_interaction.user} updated {node.key} in guild {guild.id}")
                await self._audit(
                    save_interaction, guild.id, node,
                    old_value=old_vals, new_value=list(values),
                    action="set", parent_node=parent_node,
                )
                inline = inline_host is not None
                if inline and node.post_save_hook:
                    # The inline host page also shows the menu's other settings
                    # and its toggle, which a post-save hook may change (a game
                    # switching itself on, a lobby cleared by a new category), so
                    # the page is drawn after the hook. The separate screen shows
                    # only this setting and keeps its original order. The save is
                    # already done, so a failing hook never stops the redraw.
                    try:
                        await node.post_save_hook(save_interaction, guild.id, values)
                    except Exception:
                        logger.exception("post_save_hook failed for node=%s", node.key)
                new_layout = await _render(values)
                try:
                    await self._draw(save_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=save_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh select view: %s", http_exc)
                if node.post_save_hook and not inline:
                    await node.post_save_hook(save_interaction, guild.id, values)
                if refresh_parent:
                    await refresh_parent()
            elif merged_with is not None:
                await _refuse(build_notice_layout(
                    "Not Saved",
                    f"**{node.label}** was changed by somebody else just now, or could not be "
                    "read. Nothing was saved. Look at it as it is now, then try again.",
                ))
            else:
                await _refuse(
                    build_notice_layout("Failed to save", f"Could not save **{node.label}**."),
                )

        async def on_back(back_interaction: discord.Interaction):
            if parent_node:
                # Navigate back to parent on message 2 (edit in-place)
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        on_clear_fn = None
        if node.clear_values:
            async def on_clear(clear_interaction: discord.Interaction):
                if not self._check_cooldown(clear_interaction.user.id, node.key, guild.id):
                    await clear_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                        ephemeral=True,
                    )
                    return

                await clear_interaction.response.defer(ephemeral=True)
                # The node's own gate holds for a clear as for a save (see on_save).
                if node.pre_check:
                    denied_view = await node.pre_check(clear_interaction, guild.id)
                    if denied_view is not None:
                        await clear_interaction.followup.send(view=denied_view, ephemeral=True)
                        return
                # The lock never refuses a Clear (round E3, "no dead ends"); the call
                # keeps the backstop on this write path for any later rule.
                locked_view = await lock_save_refusal(node, parent_node, guild, clearing=True)
                if locked_view is not None:
                    await clear_interaction.followup.send(view=locked_view, ephemeral=True)
                    return
                refused_view = await clear_refusal(node, clear_interaction, guild)
                if refused_view is not None:
                    await clear_interaction.followup.send(view=refused_view, ephemeral=True)
                    return
                old_vals = list(await node.get_values(guild.id)) if node.get_values else []
                success = await node.clear_values(guild.id)
                if success:
                    self._invalidate_guild_caches(guild.id)
                    # Unsetting a stored role closes its features' runtime incidents.
                    await feature_after_clear(node, guild, old_vals, parent_node)
                    # A setting a switch cannot run without (``Required(clear_turns_off=
                    # True)``) switches it off in the same Clear (2026-12-21).
                    switched_off = await required_clear_switch_offs(
                        node, guild, old_vals, parent_node, root=MAIN_PANEL,
                    )
                    logger.info(f"Admin {clear_interaction.user} cleared {node.key} in guild {guild.id}")
                    await self._audit(
                        clear_interaction, guild.id, node,
                        old_value=old_vals, new_value=[],
                        action="clear", parent_node=parent_node,
                    )
                    for item in switched_off:
                        if item.ok:
                            self._invalidate_guild_caches(guild.id)
                            await self._audit(
                                clear_interaction, guild.id, item.node,
                                old_value=item.before, new_value=item.after,
                                action="set", parent_node=item.parent,
                            )
                    new_layout = await _render([])
                    await self._draw(clear_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=clear_interaction)
                    notice = required_clear_notice(switched_off)
                    if notice is not None:
                        try:
                            await clear_interaction.followup.send(view=notice, ephemeral=True)
                        except discord.HTTPException as http_exc:
                            logger.warning("Could not send the switched-off notice: %s", http_exc)
                    if refresh_parent:
                        await refresh_parent()
                else:
                    await clear_interaction.followup.send(
                        view=build_notice_layout("Failed to clear", f"Could not clear **{node.label}**."),
                        ephemeral=True,
                    )

            on_clear_fn = on_clear

        # -- Inline create button (standard §11) --------------------------------
        # Every role/channel select editor lets the admin create the entity right
        # where it is picked - no separate create node. Flow: bot-permission check
        # at the button click -> name modal -> validate -> create -> save through
        # the same checks as picking. Every failure after the modal offers Try
        # Again with the rejected input pre-filled (Discord forbids answering a
        # modal submit with another modal, so the retry is a button hop).
        on_create_fn = None
        _create_label = "Create"
        if node.kind in ("role_select", "channel_select") and node.allow_create:
            _is_role = node.kind == "role_select"
            _chan_kind = None if _is_role else channel_kind_for_types(node.channel_types)
            _create_noun = "Role" if _is_role else {
                "category": "Category", "voice": "Voice Channel",
            }.get(_chan_kind, "Channel")
            _create_label = node.create_label or f"Create {_create_noun}"
            _create_perm = "manage_roles" if _is_role else "manage_channels"
            _name_validator = (
                validate_role_name if _is_role else validator_for_channel_kind(_chan_kind)
            )
            # Text/voice channels get an optional parent-category picker in the
            # create modal (skippable - empty means top of the channel list).
            # Categories cannot nest, and a bot-specific create_entity owns its
            # own creation contract, so neither gets the picker.
            _pick_category = (
                not _is_role
                and _chan_kind in ("text", "voice")
                and node.create_entity is None
            )
            # The select editor is refreshed via the create button's interaction
            # (a component interaction's original response is its host message);
            # a Try Again chain reuses the first button's token.
            _view_bi: list = [None]

            def _entity_display(entity) -> str:
                return _created_entity_display(entity, is_role=_is_role, chan_kind=_chan_kind)

            def _create_retry_layout(
                body: str, previous: str, previous_category: Optional[int] = None,
            ) -> discord.ui.LayoutView:
                retry_btn = discord.ui.Button(
                    label="Try Again", style=discord.ButtonStyle.primary,
                    custom_id=cid("editor", "create_retry", node.key),
                )

                async def _retry(ri: discord.Interaction):
                    # With a session the press already passed the session's check
                    # (author lock and panel access, see the registration below).
                    if session is None and not await ensure_panel_access(ri, where="create try again"):
                        return
                    await _send_create_modal(
                        ri, default=previous, category_default=previous_category,
                    )

                retry_btn.callback = _retry
                retry_row = discord.ui.ActionRow()
                retry_row.add_item(retry_btn)
                layout = discord.ui.LayoutView()
                layout.add_item(notice_container(
                    discord.ui.TextDisplay(f"## {_create_label}\n{body}"), retry_row,
                ))
                # A message of its own, so it gets the panel's author lock and access
                # check like every panel screen.
                return self._rebind_session_view(session, layout)

            async def _handle_create_submit(
                mi: discord.Interaction, raw: str, category_id: Optional[int] = None,
            ):
                # The node's own gate holds for a create as for a pick (see on_save).
                if node.pre_check:
                    denied_view = await node.pre_check(mi, guild.id)
                    if denied_view is not None:
                        await mi.response.send_message(view=denied_view, ephemeral=True)
                        return
                # Round E3: a Create is a new value, refused while a lock holds, before
                # anything is created (a form opened before the switch went off).
                locked_view = await lock_save_refusal(node, parent_node, guild)
                if locked_view is not None:
                    await mi.response.send_message(view=locked_view, ephemeral=True)
                    return
                if not self._check_cooldown(mi.user.id, node.key, guild.id):
                    await mi.response.send_message(
                        view=_create_retry_layout(
                            "Please wait a moment before trying again.", raw, category_id,
                        ),
                        ephemeral=True,
                    )
                    return
                ok, name, error = _name_validator(raw)
                if not ok:
                    await mi.response.send_message(
                        view=_create_retry_layout(
                            error or "That name is not valid.", raw, category_id,
                        ),
                        ephemeral=True,
                    )
                    return
                await mi.response.defer(ephemeral=True)
                category = None
                if _pick_category and category_id is not None:
                    category = guild.get_channel(category_id)
                    if category is None or getattr(category, "type", None) != discord.ChannelType.category:
                        await mi.followup.send(
                            view=_create_retry_layout(
                                "That category no longer exists. Pick another or leave it empty.",
                                raw,
                            ),
                            ephemeral=True,
                        )
                        return

                old_vals = list(await node.get_values(guild.id)) if node.get_values else []

                if node.create_entity is not None:
                    # Bot-specific creator: owns creation AND persistence
                    # (e.g. create-and-configure flows). Contract:
                    # async (guild, name, actor) -> (entity | None, error | None).
                    create_crashed = False
                    try:
                        entity, create_err = await node.create_entity(guild, name, mi.user)
                    except Exception:
                        logger.exception("create_entity failed for node=%s", node.key)
                        entity, create_err = None, None
                        create_crashed = True
                    if entity is None:
                        create_body = create_err or f"Could not create the {_create_noun.lower()}."
                        if create_crashed:
                            create_body = with_support_line(create_body)
                        await mi.followup.send(
                            view=_create_retry_layout(create_body, raw),
                            ephemeral=True,
                        )
                        return
                    new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                else:
                    reason = f"Admin panel: created by {mi.user}"
                    if _is_role:
                        entity = await create_role(guild, name, reason=reason)
                    else:
                        extra = {"category": category} if _pick_category else {}
                        entity = await create_channel(
                            guild, name, kind=_chan_kind, reason=reason, **extra,
                        )
                    if entity is None:
                        await mi.followup.send(
                            view=_create_retry_layout(
                                f"Discord refused to create the {_create_noun.lower()}. "
                                "Check the bot's permissions and try again.",
                                raw, category_id,
                            ),
                            ephemeral=True,
                        )
                        return
                    # Creation succeeded - save through the same checks as picking.
                    if node.max_values == 1:
                        new_vals = [entity.id]
                    else:
                        new_vals = [int(v) for v in old_vals if int(v) != entity.id] + [entity.id]
                    _feature_save = save_feature(node, parent_node)
                    if _feature_save is not None:
                        # Checked through the bot's permission manifest, as a pick is.
                        refusal = await feature_save_refusal(
                            self, node, _feature_save, guild, new_vals,
                            title="Created but not saved",
                            lead=(
                                f"{_entity_display(entity)} was created, but it cannot be "
                                f"saved to **{node.label}**:"
                            ),
                        )
                        if refusal is not None:
                            await mi.followup.send(view=refusal, ephemeral=True)
                            return
                        perm_ok, err = True, None
                        missing = lambda: ()  # noqa: E731
                    elif _is_role:
                        perm_ok, err = check_role_permissions(node, guild, entity.id)
                        missing = lambda: role_missing_permissions(node, guild, entity.id)  # noqa: E731
                    else:
                        perm_ok, err = check_channel_permissions(node, guild, entity.id)
                        missing = lambda: channel_missing_permissions(node, guild, entity.id)  # noqa: E731
                    refused_title = "Created but not saved"
                    if perm_ok and node.value_validator:
                        err = await node.value_validator(guild, new_vals)
                        missing = _validator_missing(node.value_validator, guild, new_vals)
                        refused_title = _validator_title(node.value_validator, refused_title)
                    elif perm_ok:
                        err = None
                    if err:
                        # Retyping the name will not help here - plain notice, no retry.
                        await mi.followup.send(
                            view=await _grant_notice(
                                self, guild, refused_title,
                                f"{_entity_display(entity)} was created, but it cannot be "
                                f"saved to **{node.label}**: {err}",
                                missing,
                            ),
                            ephemeral=True,
                        )
                        return
                    try:
                        success = await node.set_values(guild.id, new_vals)
                    except Exception:
                        logger.exception("Create save failed for node=%s", node.key)
                        success = False
                        save_crashed = True
                    else:
                        save_crashed = False
                    if not success:
                        not_saved_body = (
                            f"{_entity_display(entity)} was created, but saving "
                            f"**{node.label}** failed."
                        )
                        if save_crashed:
                            # set_values raised: an unexpected failure, not a refusal.
                            not_saved_body = with_support_line(not_saved_body)
                        await mi.followup.send(
                            view=build_notice_layout("Created but not saved", not_saved_body),
                            ephemeral=True,
                        )
                        return
                    if _feature_save is not None:
                        # The created role replaced the stored one: its features'
                        # runtime incidents close, as after a pick.
                        await feature_after_save(node, guild, new_vals, parent_node, before=old_vals)

                self._invalidate_guild_caches(guild.id)
                logger.info(
                    f"Admin {mi.user} created {_create_noun.lower()} {entity.id} "
                    f"for {node.key} in guild {guild.id}"
                )
                await self._audit(
                    mi, guild.id, node,
                    old_value=old_vals, new_value=new_vals,
                    action="create", parent_node=parent_node,
                )
                inline = inline_host is not None
                run_hook = node.post_save_hook is not None and node.create_entity is None
                if inline and run_hook:
                    # Drawn after the hook in inline mode, as on a pick (see on_save),
                    # and drawn even if the hook fails.
                    try:
                        await node.post_save_hook(mi, guild.id, new_vals)
                    except Exception:
                        logger.exception("post_save_hook failed for node=%s", node.key)
                try:
                    fresh = list(await node.get_values(guild.id)) if node.get_values else []
                    new_layout = await _render(fresh)
                    if _view_bi[0] is not None:
                        await self._draw(
                            _view_bi[0].edit_original_response,
                            self._rebind_session_view(session, new_layout),
                            session=session, interaction=_view_bi[0],
                        )
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh select view after create: %s", http_exc)
                if run_hook and not inline:
                    await node.post_save_hook(mi, guild.id, new_vals)
                if refresh_parent:
                    await refresh_parent()
                placed = f" under {_bold_name(category)}" if category is not None else ""
                body = f"Created {_entity_display(entity)}{placed} and saved it to **{node.label}**."
                if _is_role:
                    # Discord puts a new role at the bottom of the list, under every
                    # existing role. Where it sits decides what it outranks and whether
                    # its colour shows, and only a person can move it.
                    body += (
                        "\n\nNew roles start at the bottom of the role list. If this one "
                        "needs to sit above other roles (to outrank them, or to show its "
                        "colour on names), move it in Server Settings -> Roles."
                    )
                await mi.followup.send(
                    view=build_notice_layout(_create_label, body),
                    ephemeral=True,
                )

            async def _send_create_modal(
                bi: discord.Interaction, default: str = "",
                category_default: Optional[int] = None,
            ):
                modal = PanelInputModal(
                    title=_create_label[:45],
                    label=f"{_create_noun} name",
                    placeholder="",
                    min_length=1,
                    max_length=100,
                    default=default,
                    on_submit_callback=_handle_create_submit,
                    category_picker=_pick_category,
                    category_default=category_default,
                )
                await bi.response.send_modal(modal)

            async def on_create(create_interaction: discord.Interaction):
                perm_ok, perm_err = check_bot_guild_permission(guild, _create_perm)
                if not perm_ok:
                    await create_interaction.response.send_message(
                        view=await _grant_notice(
                            self, guild, "Missing Permission", perm_err or "",
                            lambda: bot_guild_missing_permissions(guild, _create_perm),
                        ),
                        ephemeral=True,
                    )
                    return
                # A full multi-select is refused before the modal - never create
                # an entity there is no room to save.
                if node.create_entity is None and node.max_values > 1:
                    effective_max = node.max_values
                    if node.premium_max_values is not None and await self._is_premium(guild.id):
                        effective_max = node.premium_max_values
                    current = list(await node.get_values(guild.id)) if node.get_values else []
                    if len(current) >= effective_max:
                        await create_interaction.response.send_message(
                            view=build_notice_layout(
                                "Selection Full",
                                f"**{node.label}** already holds the maximum of "
                                f"**{effective_max}**. Remove one first.",
                            ),
                            ephemeral=True,
                        )
                        return
                _view_bi[0] = create_interaction
                await _send_create_modal(create_interaction)

            on_create_fn = on_create

        layout = await _render(current_values, opening=True)
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Modal trigger nodes (on message 2) ------------------------------------

    async def _show_modal_trigger(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a modal_input PanelNode on message 2.

        Shows the current value and a Set button that opens `PanelInputModal`
        pre-filled with the current value. Validates submitted text via
        `node.modal_validator`, supports clearing when `node.clear_values` is
        defined, and refreshes the parent overview after each save.
        """
        current_values = list(await node.get_values(guild.id)) if node.get_values else []

        async def on_save(button_interaction, modal_interaction, raw_value):
            if node.modal_validator:
                ok, value, error = node.modal_validator(raw_value)
                if not ok:
                    # Validation failure: orange notice + rebuild Message 2 with attempted value
                    # so the user can re-open the modal pre-filled and correct it.
                    await modal_interaction.response.send_message(
                        view=build_notice_layout("Invalid Input", error or "Please try again."),
                        ephemeral=True,
                    )
                    try:
                        new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                        retry_layout = build_modal_trigger_view(
                            node, new_vals, guild, on_save, on_back, on_clear_fn, back_label,
                            attempted=raw_value,
                            is_premium=await self._is_premium(guild.id),
                        )
                        await self._draw(button_interaction.edit_original_response, self._rebind_session_view(session, retry_layout), session=session, interaction=button_interaction)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not rebuild modal trigger after validation fail: %s", http_exc)
                    return
            else:
                value = raw_value

            # The node's submit gate (opt-in): the state at the moment of the save, judged
            # before the cooldown and the write. A clear never runs it. Refused like the
            # validator: the notice, then Message 2 again with the attempted value.
            if node.submit_check is not None and not (not value and node.clear_values):
                refused_view = await node.submit_check(modal_interaction, guild.id, value)
                if refused_view is not None:
                    await modal_interaction.response.send_message(view=refused_view, ephemeral=True)
                    try:
                        new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                        retry_layout = build_modal_trigger_view(
                            node, new_vals, guild, on_save, on_back, on_clear_fn, back_label,
                            attempted=raw_value,
                            is_premium=await self._is_premium(guild.id),
                        )
                        await self._draw(button_interaction.edit_original_response, self._rebind_session_view(session, retry_layout), session=session, interaction=button_interaction)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not rebuild modal trigger after a refused submit: %s", http_exc)
                    return

            if not self._check_cooldown(button_interaction.user.id, node.key, guild.id):
                await modal_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                    ephemeral=True,
                )
                return

            await modal_interaction.response.defer(ephemeral=True)

            old_vals = list(await node.get_values(guild.id)) if node.get_values else []
            cleared = not value and node.clear_values
            # Round E3: the lock's backstop on this write path (an emptied field is a
            # clear and always goes through; new text is refused while the lock holds).
            locked_view = await lock_save_refusal(node, parent_node, guild, [value],
                                                  clearing=bool(cleared))
            if locked_view is not None:
                await modal_interaction.followup.send(view=locked_view, ephemeral=True)
                return
            # The node's clear gate (opt-in): an emptied field is a Clear.
            if cleared:
                refused_view = await clear_refusal(node, modal_interaction, guild)
                if refused_view is not None:
                    await modal_interaction.followup.send(view=refused_view, ephemeral=True)
                    return
            try:
                if cleared:
                    success = await node.clear_values(guild.id)
                else:
                    success = await node.set_values(guild.id, [value])
            except Exception as save_exc:
                logger.exception("Save failed for node=%s", node.key)
                await modal_interaction.followup.send(
                    view=build_failure_notice_layout(
                        "Failed to save",
                        f"Could not save **{node.label}**.",
                    ),
                    ephemeral=True,
                )
                return

            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {button_interaction.user} updated {node.key} in guild {guild.id}")
                new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                await self._audit(
                    button_interaction, guild.id, node,
                    old_value=old_vals,
                    new_value=[] if cleared else [value],
                    action="clear" if cleared else "set",
                    parent_node=parent_node,
                )
                new_layout = build_modal_trigger_view(node, new_vals, guild, on_save, on_back, on_clear_fn, back_label, is_premium=await self._is_premium(guild.id))
                try:
                    await self._draw(button_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=button_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh modal trigger view: %s", http_exc)
                if node.post_save_hook:
                    await node.post_save_hook(modal_interaction, guild.id, [value])
                if refresh_parent:
                    await refresh_parent()
            else:
                await modal_interaction.followup.send(
                    view=build_notice_layout(
                        "Failed to save",
                        f"Could not save **{node.label}**.",
                    ),
                    ephemeral=True,
                )

        async def on_back(back_interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        on_clear_fn = None
        if node.clear_values:
            async def on_clear(clear_interaction):
                if not self._check_cooldown(clear_interaction.user.id, node.key, guild.id):
                    await clear_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                        ephemeral=True,
                    )
                    return
                await clear_interaction.response.defer(ephemeral=True)
                # Round E3: a Clear is never refused by a lock (the backstop's rule A).
                locked_view = await lock_save_refusal(node, parent_node, guild, clearing=True)
                if locked_view is not None:
                    await clear_interaction.followup.send(view=locked_view, ephemeral=True)
                    return
                refused_view = await clear_refusal(node, clear_interaction, guild)
                if refused_view is not None:
                    await clear_interaction.followup.send(view=refused_view, ephemeral=True)
                    return
                old_vals = list(await node.get_values(guild.id)) if node.get_values else []
                success = await node.clear_values(guild.id)
                if success:
                    self._invalidate_guild_caches(guild.id)
                    logger.info(f"Admin {clear_interaction.user} cleared {node.key} in guild {guild.id}")
                    await self._audit(
                        clear_interaction, guild.id, node,
                        old_value=old_vals, new_value=[],
                        action="clear", parent_node=parent_node,
                    )
                    new_layout = build_modal_trigger_view(node, [], guild, on_save, on_back, on_clear_fn, back_label, is_premium=await self._is_premium(guild.id))
                    await self._draw(clear_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=clear_interaction)
                    if refresh_parent:
                        await refresh_parent()
                else:
                    await clear_interaction.followup.send(
                        view=build_notice_layout("Failed to clear", f"Could not clear **{node.label}**."),
                        ephemeral=True,
                    )

            on_clear_fn = on_clear

        layout = build_modal_trigger_view(node, current_values, guild, on_save, on_back, on_clear_fn, back_label, is_premium=await self._is_premium(guild.id))
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Dual modal trigger nodes (on message 2) --------------------------------

    async def _show_dual_modal_trigger(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a dual_modal_input PanelNode on message 2.

        Shows both stored fields and an Edit button that opens a two-field modal
        pre-filled with the current values. Persists `[val1, val2]` via
        `node.set_values` and refreshes the parent overview on success.
        """
        current_values = list(await node.get_values(guild.id)) if node.get_values else []

        async def on_save(button_interaction, modal_interaction, val1, val2):
            if not self._check_cooldown(button_interaction.user.id, node.key, guild.id):
                await modal_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                    ephemeral=True,
                )
                return

            await modal_interaction.response.defer(ephemeral=True)
            # Round E3: the lock's backstop on this write path.
            locked_view = await lock_save_refusal(node, parent_node, guild, [val1, val2])
            if locked_view is not None:
                await modal_interaction.followup.send(view=locked_view, ephemeral=True)
                return
            old_vals = list(await node.get_values(guild.id)) if node.get_values else []
            success = await node.set_values(guild.id, [val1, val2])
            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {button_interaction.user} updated {node.key} in guild {guild.id}")
                new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                await self._audit(
                    button_interaction, guild.id, node,
                    old_value=old_vals, new_value=[val1, val2],
                    action="set", parent_node=parent_node,
                )
                new_layout = build_dual_modal_trigger_view(node, new_vals, guild, on_save, on_back, back_label, is_premium=await self._is_premium(guild.id))
                try:
                    await self._draw(button_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=button_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh dual modal view: %s", http_exc)
                if refresh_parent:
                    await refresh_parent()
            else:
                await modal_interaction.followup.send(
                    view=build_notice_layout("Failed to save", f"Could not save **{node.label}**."),
                    ephemeral=True,
                )

        async def on_back(back_interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        layout = build_dual_modal_trigger_view(node, current_values, guild, on_save, on_back, back_label, is_premium=await self._is_premium(guild.id))
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- File upload nodes (on message 2) --------------------------------------

    async def _show_file_upload(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a file_upload PanelNode on message 2.

        Wires Upload (opens PanelFileUploadModal) -> node.set_values([attachment]),
        and Clear -> node.clear_values(). Refreshes the view in place after each
        action and bubbles a refresh up to message 1 via refresh_parent.
        """
        current_values = list(await node.get_values(guild.id)) if node.get_values else []

        async def on_upload(button_interaction, modal_interaction, attachment):
            if not self._check_cooldown(button_interaction.user.id, node.key, guild.id):
                await modal_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                    ephemeral=True,
                )
                return
            await modal_interaction.response.defer(ephemeral=True)

            # Round E3: an upload is new content, refused while a lock holds (the
            # backstop on this write path; a screen opened before the switch went off).
            locked_view = await lock_save_refusal(node, parent_node, guild)
            if locked_view is not None:
                await modal_interaction.followup.send(view=locked_view, ephemeral=True)
                return

            # Upload contract: the engine reads the attachment and hands set_values the
            # decoded UTF-8 text (str) -- never the raw discord.Attachment. When the node
            # declares a schema_validator it runs against the PARSED JSON payload here,
            # before anything is persisted (see PanelNode.schema_validator), and then the
            # node's upload_check, which judges the same payload in this server.
            try:
                raw_bytes = await attachment.read()
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                await modal_interaction.followup.send(
                    view=build_notice_layout("Invalid file", "The uploaded file is not valid UTF-8 text."),
                    ephemeral=True,
                )
                return
            except Exception as read_exc:
                logger.exception("Failed to read upload for node=%s", node.key)
                await modal_interaction.followup.send(
                    view=build_failure_notice_layout(
                        "Upload failed", "Could not read the file.",
                    ),
                    ephemeral=True,
                )
                return

            if node.schema_validator or node.upload_check:
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError as json_exc:
                    await modal_interaction.followup.send(
                        view=build_notice_layout("Invalid JSON", f"The file is not valid JSON: {json_exc}"),
                        ephemeral=True,
                    )
                    return
                if node.schema_validator:
                    ok, error = node.schema_validator(parsed)
                    if not ok:
                        await modal_interaction.followup.send(
                            view=build_notice_layout("Invalid file", error or "The file did not pass validation."),
                            ephemeral=True,
                        )
                        return
                refused_view = await upload_refusal(node, modal_interaction, guild, parsed)
                if refused_view is not None:
                    await modal_interaction.followup.send(view=refused_view, ephemeral=True)
                    return

            try:
                success = await node.set_values(guild.id, [text])
            except Exception as save_exc:
                logger.exception("Upload save failed for node=%s", node.key)
                await modal_interaction.followup.send(
                    view=build_failure_notice_layout(
                        "Failed to upload", f"Could not save **{node.label}**.",
                    ),
                    ephemeral=True,
                )
                return
            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {button_interaction.user} uploaded {node.key} in guild {guild.id}")
                new_vals = list(await node.get_values(guild.id)) if node.get_values else []
                await self._audit(
                    button_interaction, guild.id, node,
                    old_value=None,
                    new_value=getattr(attachment, "filename", "uploaded"),
                    action="set", parent_node=parent_node,
                )
                new_layout = build_file_upload_view(
                    node, new_vals, guild, on_back, on_clear_fn, back_label, on_upload=on_upload,
                    is_premium=await self._is_premium(guild.id),
                )
                try:
                    await self._draw(button_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=button_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh file upload view: %s", http_exc)
                if node.post_save_hook:
                    await node.post_save_hook(modal_interaction, guild.id, [attachment])
                if refresh_parent:
                    await refresh_parent()
            else:
                await modal_interaction.followup.send(
                    view=build_notice_layout("Failed to upload", f"Could not upload **{node.label}**."),
                    ephemeral=True,
                )

        async def on_back(back_interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        on_clear_fn = None
        if node.clear_values:
            async def on_clear(clear_interaction):
                if not self._check_cooldown(clear_interaction.user.id, node.key, guild.id):
                    await clear_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                        ephemeral=True,
                    )
                    return
                await clear_interaction.response.defer(ephemeral=True)
                # Round E3: a Clear is never refused by a lock (the backstop's rule A).
                locked_view = await lock_save_refusal(node, parent_node, guild, clearing=True)
                if locked_view is not None:
                    await clear_interaction.followup.send(view=locked_view, ephemeral=True)
                    return
                refused_view = await clear_refusal(node, clear_interaction, guild)
                if refused_view is not None:
                    await clear_interaction.followup.send(view=refused_view, ephemeral=True)
                    return
                success = await node.clear_values(guild.id)
                if success:
                    self._invalidate_guild_caches(guild.id)
                    logger.info(f"Admin {clear_interaction.user} cleared {node.key} in guild {guild.id}")
                    await self._audit(
                        clear_interaction, guild.id, node,
                        old_value=None, new_value=None,
                        action="clear", parent_node=parent_node,
                    )
                    new_layout = build_file_upload_view(
                        node, [], guild, on_back, on_clear_fn, back_label, on_upload=on_upload,
                        is_premium=await self._is_premium(guild.id),
                    )
                    try:
                        await self._draw(clear_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=clear_interaction)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not refresh file upload view after clear: %s", http_exc)
                    if refresh_parent:
                        await refresh_parent()
                else:
                    await clear_interaction.followup.send(
                        view=build_notice_layout("Failed to clear", f"Could not clear **{node.label}**."),
                        ephemeral=True,
                    )

            on_clear_fn = on_clear

        layout = build_file_upload_view(
            node, current_values, guild, on_back, on_clear_fn, back_label, on_upload=on_upload,
            is_premium=await self._is_premium(guild.id),
        )
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Dict editor nodes (on message 2) --------------------------------------

    async def _show_dict_editor(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a dict_editor PanelNode on message 2.

        Generic key->value map editor. Buttons: Add, Edit (select an existing key),
        Remove (select an existing key). Persists through node.dict_set_value /
        node.dict_remove_value, validating the key via node.dict_key_validator and
        the value via node.dict_value_validator when present.

        The input shape follows node.dict_key_kind / node.dict_value_kind, so an
        admin never has to type a snowflake id:
          text -> text (both default): one dual-field modal, exactly as before.
          channel -> text: Add opens a ChannelSelect screen, then the value modal;
              Edit re-opens only the value modal, because a channel key is fixed
              (change one by removing the entry and adding it again).
          text -> role: Add opens a one-field key modal, then a RoleSelect screen;
              Edit re-opens the key modal pre-filled, then the RoleSelect
              pre-filled, so both the key and the role can change.
          channel -> role: both screens, no modal at all (a channel key is fixed,
              so Edit goes straight to the RoleSelect).
        Role values are permission-checked before they are persisted (Manage Roles,
        role exists, never @everyone, never integration-managed, below the bot's
        top role).
        """
        key_is_channel = node.dict_key_kind == "channel"
        value_is_role = node.dict_value_kind == "role"

        async def fetch_current() -> dict:
            try:
                return dict(await node.dict_get_values(guild.id)) if node.dict_get_values else {}
            except Exception:
                return {}

        async def _build_view():
            current = await fetch_current()
            return build_dict_editor_view(
                node, current,
                on_add=on_add,
                on_edit=on_edit,
                on_remove=on_remove,
                on_back=on_back,
                back_label=back_label,
                is_premium=await self._is_premium(guild.id),
                guild=guild,
            )

        def _validate_key(raw_key) -> tuple[bool, str, str]:
            """Return (ok, normalized_key, error) for a candidate key.

            An empty key is always rejected. When the node supplies a
            dict_key_validator it also parses/normalizes the key, and a parsed
            value that is not None is stored in its string form (so a typed key
            such as "05" lands as "5").
            """
            key = str(raw_key).strip()
            if not key:
                return False, "", "Key cannot be empty."
            if node.dict_key_validator:
                ok, error_msg, parsed = node.dict_key_validator(key)
                if not ok:
                    return False, key, error_msg or "Invalid key."
                if parsed is not None:
                    key = str(parsed)
            return True, key, ""

        async def _refuse_entry(resp_interaction, ui_interaction, notice_view) -> None:
            """Answer a refused entry AND redraw the editor on its stored state.

            Same contract as ``_show_select``'s ``_refuse``: without the redraw a
            refused pick stays highlighted in whatever picker screen message 2 is
            showing, looking accepted. The rebuilt entries view mints fresh select
            ids (see panel_engine._select_nonce), so the client always resets.
            Answers whichever response is still open: a modal submit spends its
            response on the notice, a component defers-then-follows-up, and an
            already-answered interaction just gets the followup.
            """
            if resp_interaction.response.is_done():
                await resp_interaction.followup.send(view=notice_view, ephemeral=True)
            elif resp_interaction.type is discord.InteractionType.modal_submit:
                await resp_interaction.response.send_message(view=notice_view, ephemeral=True)
            else:
                await resp_interaction.response.defer(ephemeral=True)
                await resp_interaction.followup.send(view=notice_view, ephemeral=True)
            try:
                await self._draw(
                    ui_interaction.edit_original_response,
                    self._rebind_session_view(session, await _build_view()),
                    session=session, interaction=ui_interaction,
                )
            except discord.HTTPException as http_exc:
                logger.warning("Could not redraw dict editor after refusal: %s", http_exc)

        async def _persist(ui_interaction, resp_interaction, raw_key, raw_value, *, original_key=None):
            """Validate and write a single entry.

            ``ui_interaction`` owns message 2 - its original response is refreshed
            with the rebuilt editor on success. ``resp_interaction`` is the one
            Discord is still waiting on and must be answered. They are the same
            interaction whenever the final step is a component (the role picker)
            instead of a modal. Every refusal goes through ``_refuse_entry`` so
            the screen is redrawn and no stale pick survives.
            """
            ok, key, error_msg = _validate_key(raw_key)
            if not ok:
                await _refuse_entry(
                    resp_interaction, ui_interaction,
                    build_notice_layout("Invalid Key", error_msg),
                )
                return

            # A channel key honors the node's required_channel_perms, same as a
            # channel_select leaf - without it a per-channel entry can point at a
            # channel the bot cannot even see, leaving the setting silently inert.
            if key_is_channel and node.required_channel_perms:
                try:
                    perm_ok, perm_err = check_channel_permissions(node, guild, int(key))
                except (TypeError, ValueError):
                    perm_ok, perm_err = False, "That channel could not be read. Please pick it again."
                if not perm_ok:
                    await _refuse_entry(
                        resp_interaction, ui_interaction,
                        await _grant_notice(
                            self, guild, "Permission Issue", perm_err,
                            # An unreadable key is not a permission problem: no link.
                            lambda: channel_missing_permissions(node, guild, int(key))
                            if str(key).isdigit() else (),
                        ),
                    )
                    return

            if value_is_role:
                # A role this bot is expected to hand out must always clear the same
                # bar as a requires_role_manage role_select.
                try:
                    role_id = int(raw_value)
                except (TypeError, ValueError):
                    await _refuse_entry(
                        resp_interaction, ui_interaction,
                        build_notice_layout(
                            "Invalid Role", "That role could not be read. Please pick it again.",
                        ),
                    )
                    return
                perm_ok, perm_err = check_assignable_role(guild, role_id)
                if not perm_ok:
                    await _refuse_entry(
                        resp_interaction, ui_interaction,
                        await _grant_notice(
                            self, guild, "Permission Issue", perm_err,
                            lambda: assignable_role_missing_permissions(guild, role_id),
                        ),
                    )
                    return
                # Business-rule gate on the picked role (a native RoleSelect
                # cannot exclude roles, so conflicts are refused here instead).
                if node.dict_value_role_validator:
                    rule_ok, rule_err = await node.dict_value_role_validator(guild, role_id)
                    if not rule_ok:
                        await _refuse_entry(
                            resp_interaction, ui_interaction,
                            build_notice_layout(
                                "Role Already In Use", rule_err or "That role cannot be used here.",
                            ),
                        )
                        return
                value = str(role_id)
            elif node.dict_value_validator:
                ok, error_msg, parsed = node.dict_value_validator(raw_value)
                if not ok:
                    await _refuse_entry(
                        resp_interaction, ui_interaction,
                        build_notice_layout(
                            "Invalid Value", error_msg or "Invalid value.",
                        ),
                    )
                    return
                value = parsed
            else:
                value = raw_value

            if not self._check_cooldown(ui_interaction.user.id, node.key, guild.id):
                await _refuse_entry(
                    resp_interaction, ui_interaction,
                    build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                )
                return
            await resp_interaction.response.defer(ephemeral=True)

            # Round E3: an added or edited entry is a change, refused while a lock holds
            # (removing one never is, see on_remove).
            locked_view = await lock_save_refusal(node, parent_node, guild)
            if locked_view is not None:
                await _refuse_entry(resp_interaction, ui_interaction, locked_view)
                return

            current = await fetch_current()
            if (
                node.dict_max_entries is not None
                and original_key is None
                and key not in current
                and len(current) >= node.dict_max_entries
            ):
                await _refuse_entry(
                    resp_interaction, ui_interaction,
                    build_notice_layout(
                        "Limit Reached",
                        f"Maximum **{node.dict_max_entries}** entries reached.",
                    ),
                )
                return

            success = await node.dict_set_value(guild.id, key, value) if node.dict_set_value else False
            # Rename: remove the OLD key only after the new value is safely written,
            # so a failed write can't leave the entry deleted with no replacement.
            if success and original_key is not None and original_key != key and node.dict_remove_value:
                await node.dict_remove_value(guild.id, original_key)
            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {ui_interaction.user} updated {node.key}[{key}] in guild {guild.id}")
                await self._audit(
                    ui_interaction, guild.id, node,
                    old_value={original_key: current.get(original_key)} if original_key else None,
                    new_value={key: value},
                    action="set", parent_node=parent_node,
                    section=node.key,
                )
                new_layout = await _build_view()
                try:
                    await self._draw(ui_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=ui_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh dict editor: %s", http_exc)
                if refresh_parent:
                    await refresh_parent()
            else:
                await _refuse_entry(
                    resp_interaction, ui_interaction,
                    build_notice_layout(
                        "Failed to save",
                        f"Could not save **{node.label}** entry.",
                    ),
                )

        # -- Picker steps (only reached when a new dict_*_kind is set) ----------

        async def on_picker_back(back_interaction: discord.Interaction):
            """Leave a picker step without changing anything - back to the entries."""
            await self._draw(
                back_interaction.response.edit_message,
                self._rebind_session_view(session, await _build_view()),
                session=session, interaction=back_interaction,
            )

        async def _open_value_modal(trigger_interaction, key, *, original_key, default_value=""):
            """One-field value modal for an already-decided key (channel-key flow)."""
            async def _submit(mi, raw):
                await _persist(trigger_interaction, mi, key, raw, original_key=original_key)

            modal = PanelInputModal(
                title=(f"Edit {node.label}" if original_key is not None else f"Add {node.label}")[:45],
                label=(node.dict_value_label or "Value")[:45],
                placeholder="",
                min_length=1,
                max_length=node.modal_max_length_2 or 500,
                default=default_value,
                on_submit_callback=_submit,
            )
            await trigger_interaction.response.send_modal(modal)

        def _make_role_pick(entry_key, original_key):
            """Bind one entry's key to the role picker's pick callback."""
            async def _on_role_pick(role_interaction: discord.Interaction, role_id: int):
                await _persist(
                    role_interaction, role_interaction, entry_key, str(role_id),
                    original_key=original_key,
                )

            return _on_role_pick

        async def _role_picker_layout(entry_key, original_key, current_role_id):
            return build_dict_value_role_view(
                node, entry_key,
                current_role_id=current_role_id,
                on_pick=_make_role_pick(entry_key, original_key),
                on_back=on_picker_back,
                back_label="Back",
                is_premium=await self._is_premium(guild.id),
                guild=guild,
            )

        async def _continue_after_key(component_interaction, key, original_key, current_value):
            """Run the value step for a key just chosen on a component screen."""
            if value_is_role:
                layout = await _role_picker_layout(key, original_key, current_value)
                await self._draw(
                    component_interaction.response.edit_message,
                    self._rebind_session_view(session, layout),
                    session=session, interaction=component_interaction,
                )
            else:
                await _open_value_modal(
                    component_interaction, key,
                    original_key=original_key,
                    default_value="" if current_value is None else str(current_value),
                )

        async def on_channel_pick(channel_interaction: discord.Interaction, channel_id: int):
            current = await fetch_current()
            key = str(channel_id)
            # Picking a channel that already has an entry edits that entry rather
            # than tripping the max-entries guard with a duplicate.
            await _continue_after_key(
                channel_interaction, key,
                key if key in current else None,
                current.get(key),
            )

        async def on_add(bi: discord.Interaction):
            if key_is_channel:
                layout = build_dict_key_channel_view(
                    node,
                    on_pick=on_channel_pick,
                    on_back=on_picker_back,
                    back_label="Back",
                    is_premium=await self._is_premium(guild.id),
                )
                await self._draw(bi.response.edit_message, self._rebind_session_view(session, layout), session=session, interaction=bi)
                return

            if value_is_role:
                async def _submit_key(mi: discord.Interaction, raw_key: str):
                    ok, key, error_msg = _validate_key(raw_key)
                    if not ok:
                        await mi.response.send_message(
                            view=build_notice_layout("Invalid Key", error_msg),
                            ephemeral=True,
                        )
                        return
                    current = await fetch_current()
                    if (
                        node.dict_max_entries is not None
                        and key not in current
                        and len(current) >= node.dict_max_entries
                    ):
                        await mi.response.send_message(
                            view=build_notice_layout(
                                "Limit Reached",
                                f"Maximum **{node.dict_max_entries}** entries reached.",
                            ),
                            ephemeral=True,
                        )
                        return
                    # The role picker is a screen, not a modal: acknowledge the modal
                    # submit, then swap message 2 (the Add button's message) to it.
                    await mi.response.defer(ephemeral=True)
                    layout = await _role_picker_layout(
                        key, key if key in current else None, current.get(key),
                    )
                    try:
                        await self._draw(bi.edit_original_response, self._rebind_session_view(session, layout), session=session, interaction=bi)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not open role picker for %s: %s", node.key, http_exc)

                modal = PanelInputModal(
                    title=f"Add {node.label}"[:45],
                    label=(node.dict_key_label or "Key")[:45],
                    placeholder="",
                    min_length=1,
                    max_length=node.modal_max_length,
                    default="",
                    on_submit_callback=_submit_key,
                )
                await bi.response.send_modal(modal)
                return

            async def _submit(mi, raw1, raw2):
                await _persist(bi, mi, raw1, raw2)

            modal = _PanelDualInputModal(
                title=f"Add {node.label}"[:45],
                label=node.dict_key_label or "Key",
                placeholder="",
                min_length=1,
                max_length=node.modal_max_length,
                default="",
                label_2=node.dict_value_label or "Value",
                placeholder_2="",
                min_length_2=0,
                max_length_2=node.modal_max_length_2 or 500,
                default_2="",
                on_submit_callback=_submit,
            )
            await bi.response.send_modal(modal)

        async def on_edit(bi: discord.Interaction, original_key: str):
            current = await fetch_current()
            current_value = current.get(original_key, "")

            if key_is_channel and value_is_role:
                # A channel key is fixed - editing changes only the role. Change a
                # key by removing the entry and adding it again.
                layout = await _role_picker_layout(
                    str(original_key), original_key, current_value,
                )
                await self._draw(bi.response.edit_message, self._rebind_session_view(session, layout), session=session, interaction=bi)
                return

            if value_is_role:
                # A text key is editable: re-open the key modal pre-filled, then
                # the role picker - the same two steps as Add. _persist handles the
                # rename (write new key, then drop the old one).
                async def _submit_key(mi: discord.Interaction, raw_key: str):
                    ok, key, error_msg = _validate_key(raw_key)
                    if not ok:
                        await mi.response.send_message(
                            view=build_notice_layout("Invalid Key", error_msg),
                            ephemeral=True,
                        )
                        return
                    # The role picker is a screen, not a modal: acknowledge the modal
                    # submit, then swap message 2 (the edit select's message) to it.
                    await mi.response.defer(ephemeral=True)
                    layout = await _role_picker_layout(key, original_key, current_value)
                    try:
                        await self._draw(bi.edit_original_response, self._rebind_session_view(session, layout), session=session, interaction=bi)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not open role picker for %s: %s", node.key, http_exc)

                modal = PanelInputModal(
                    title=f"Edit {node.label}"[:45],
                    label=(node.dict_key_label or "Key")[:45],
                    placeholder="",
                    min_length=1,
                    max_length=node.modal_max_length,
                    default=str(original_key),
                    on_submit_callback=_submit_key,
                )
                await bi.response.send_modal(modal)
                return

            if key_is_channel:
                # A channel key is fixed - editing changes only the value. Change a
                # key by removing the entry and adding it again.
                await _open_value_modal(
                    bi, str(original_key),
                    original_key=original_key,
                    default_value=str(current_value),
                )
                return

            async def _submit(mi, raw1, raw2):
                await _persist(bi, mi, raw1, raw2, original_key=original_key)

            modal = _PanelDualInputModal(
                title=f"Edit {original_key}"[:45],
                label=node.dict_key_label or "Key",
                placeholder="",
                min_length=1,
                max_length=node.modal_max_length,
                default=str(original_key),
                label_2=node.dict_value_label or "Value",
                placeholder_2="",
                min_length_2=0,
                max_length_2=node.modal_max_length_2 or 500,
                default_2=str(current_value),
                on_submit_callback=_submit,
            )
            await bi.response.send_modal(modal)

        async def on_remove(remove_interaction: discord.Interaction, target_key: str):
            if not self._check_cooldown(remove_interaction.user.id, node.key, guild.id):
                await remove_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                    ephemeral=True,
                )
                return
            await remove_interaction.response.defer(ephemeral=True)
            # Round E3: removing an entry is a reduction, never refused by a lock.
            locked_view = await lock_save_refusal(node, parent_node, guild, clearing=True)
            if locked_view is not None:
                await remove_interaction.followup.send(view=locked_view, ephemeral=True)
                return
            refused_view = await clear_refusal(node, remove_interaction, guild)
            if refused_view is not None:
                await remove_interaction.followup.send(view=refused_view, ephemeral=True)
                return
            old_map = await fetch_current()
            success = await node.dict_remove_value(guild.id, target_key) if node.dict_remove_value else False
            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {remove_interaction.user} removed {node.key}[{target_key}] in guild {guild.id}")
                await self._audit(
                    remove_interaction, guild.id, node,
                    old_value={target_key: old_map.get(target_key)},
                    new_value=None,
                    action="remove", parent_node=parent_node,
                    section=node.key,
                )
                new_layout = await _build_view()
                try:
                    await self._draw(remove_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=remove_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh dict editor after remove: %s", http_exc)
                if refresh_parent:
                    await refresh_parent()
            else:
                await remove_interaction.followup.send(
                    view=build_notice_layout(
                        "Failed to remove",
                        f"Could not remove **{target_key}** from {node.label}.",
                    ),
                    ephemeral=True,
                )

        async def on_back(back_interaction: discord.Interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        layout = await _build_view()
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Paginated list nodes (on message 2) -----------------------------------

    async def _show_paginated_list(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a paginated_list PanelNode on message 2.

        Browses ``node.list_get_items`` in pages of ``node.list_page_size``; an
        optional destructive per-item action (``node.list_action``) runs behind a
        Confirm/Cancel step. The per-item Select is bounded to the current page,
        so it never exceeds Discord's 25-option cap.
        """
        page_size = max(1, node.list_page_size)
        page_state = {"page": 0}
        is_premium = await self._is_premium(guild.id)

        async def _fetch_items() -> list:
            if node.list_get_items is None:
                return []
            try:
                return list(await node.list_get_items(guild.id))
            except Exception as e:
                logger.exception(f"Failed to load list items for {node.key}: {e}")
                return []

        async def _build_list_layout() -> discord.ui.LayoutView:
            items = await _fetch_items()
            total = len(items)
            total_pages = max(1, (total + page_size - 1) // page_size)
            page_state["page"] = max(0, min(page_state["page"], total_pages - 1))
            start = page_state["page"] * page_size
            page_items = items[start:start + page_size]
            return build_paginated_list_view(
                node, page_items, page_state["page"], total, guild,
                on_list_prev, on_list_next, on_list_pick, on_list_back,
                back_label, is_premium=is_premium, on_extra=on_list_extra,
                description_override=await self._resolve_async_description(node, guild),
            )

        async def on_list_extra(extra_interaction: discord.Interaction):
            """Run the node's extra action (a create wizard, typically) under the
            same contract as an action node's ``on_run``. ``ctx.parent_node`` is
            THIS list node, so a flow's back-to-panel lands back on the list."""
            if node.list_extra_action is None:
                return
            ctx = ActionContext(
                session=session,
                parent_node=node,
                grandparent_node=parent_node,
                edit=True,
                refresh_parent=refresh_parent,
                is_premium=is_premium,
                back_label=back_label,
            )
            action_session = _ACTION_SESSION.set(session)
            try:
                await node.list_extra_action(self, extra_interaction, guild, ctx)
            except Exception:
                logger.exception("list extra action failed for %s", node.key)
                try:
                    notice = build_failure_notice_layout(
                        "Something went wrong",
                        f"Could not open **{node.list_extra_action_label or node.label}**.",
                    )
                    if extra_interaction.response.is_done():
                        await extra_interaction.followup.send(view=notice, ephemeral=True)
                    else:
                        await extra_interaction.response.send_message(view=notice, ephemeral=True)
                except Exception:
                    logger.exception("failed to send extra-action failure notice for %s", node.key)
            finally:
                _ACTION_SESSION.reset(action_session)

        async def on_list_prev(prev_interaction: discord.Interaction):
            page_state["page"] = max(0, page_state["page"] - 1)
            await self._draw(prev_interaction.response.edit_message, self._rebind_session_view(session, await _build_list_layout()), session=session, interaction=prev_interaction)

        async def on_list_next(next_interaction: discord.Interaction):
            page_state["page"] += 1
            await self._draw(next_interaction.response.edit_message, self._rebind_session_view(session, await _build_list_layout()), session=session, interaction=next_interaction)

        async def on_list_back(back_interaction: discord.Interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node,
                    edit=True,
                    refresh_parent=refresh_parent,
                    session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        async def on_list_pick(pick_interaction: discord.Interaction, value: str):
            if node.list_action is None:
                return
            items = await _fetch_items()
            chosen = next(
                (it for it in items if str(node.list_item_value(it)) == str(value)),
                None,
            )
            if chosen is None:
                # Item already gone (deleted elsewhere / list refreshed) - re-render.
                await self._draw(pick_interaction.response.edit_message, self._rebind_session_view(session, await _build_list_layout()), session=session, interaction=pick_interaction)
                return

            confirm_text = (
                node.list_action_confirm_line(chosen)
                if node.list_action_confirm_line is not None
                else node.list_format_line(chosen, 0)
            )
            action_label = node.list_action_label or "Confirm"
            audit_value: object = str(value)
            if node.list_action_audit_value is not None:
                try:
                    audit_value = node.list_action_audit_value(chosen)
                except Exception as e:
                    logger.warning(f"No history name for {node.key} ({value}): {type(e).__name__}")

            async def on_list_confirm(confirm_interaction: discord.Interaction):
                if not self._check_cooldown(confirm_interaction.user.id, node.key, guild.id):
                    await confirm_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Please wait a moment before trying again."),
                        ephemeral=True,
                    )
                    return
                await confirm_interaction.response.defer(ephemeral=True)
                action_crashed = False
                try:
                    success = await node.list_action(guild.id, value)
                except Exception as e:
                    logger.exception(f"List action failed for {node.key} ({value}): {e}")
                    success = False
                    action_crashed = True

                if success:
                    self._invalidate_guild_caches(guild.id)
                    logger.info(
                        f"Admin {confirm_interaction.user} ran '{action_label}' on "
                        f"{node.key} ({value}) in guild {guild.id}"
                    )
                    await self._audit(
                        confirm_interaction, guild.id, node,
                        old_value=audit_value, new_value=None,
                        action="delete", parent_node=parent_node,
                    )
                    try:
                        await self._draw(confirm_interaction.edit_original_response, self._rebind_session_view(session, await _build_list_layout()), session=session, interaction=confirm_interaction)
                    except discord.HTTPException as http_exc:
                        logger.warning("Could not refresh paginated list: %s", http_exc)
                    if refresh_parent:
                        await refresh_parent()
                else:
                    failed_body = f"Failed to {action_label.lower()} the selected item."
                    if action_crashed:
                        failed_body = with_support_line(failed_body)
                    await confirm_interaction.followup.send(
                        view=build_notice_layout("Failed", failed_body),
                        ephemeral=True,
                    )

            async def on_list_cancel(cancel_interaction: discord.Interaction):
                await self._draw(cancel_interaction.response.edit_message, self._rebind_session_view(session, await _build_list_layout()), session=session, interaction=cancel_interaction)

            confirm_layout = build_confirm_view(
                f"{action_label}?",
                confirm_text,
                on_list_confirm,
                on_list_cancel,
                confirm_label=action_label,
                key=node.key,
            )
            await self._draw(pick_interaction.response.edit_message, self._rebind_session_view(session, confirm_layout), session=session, interaction=pick_interaction)

        layout = await _build_list_layout()
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Grouped paginated select nodes (on message 2) -------------------------

    async def _show_grouped_paginated_select(
        self, interaction, node, guild, parent_node, grandparent_node, edit, back_label, refresh_parent, session=None,
    ):
        """Render a grouped_paginated_select PanelNode on message 2.

        Two-step picker: pick a group, then pick an item within it (the item step
        is paginated via build_paginated_list_view). Picking an item auto-saves it
        through the normal get_values/set_values leaf contract and returns to the
        parent menu so the overview reflects the new value.
        """
        page_size = max(1, node.list_page_size)
        state: dict = {"region": None, "page": 0}
        is_premium = await self._is_premium(guild.id)

        async def _build_region_layout() -> discord.ui.LayoutView:
            regions = list(node.group_get_groups()) if node.group_get_groups else []
            saved: list = []
            if node.get_values:
                try:
                    saved = list(await node.get_values(guild.id))
                except Exception:
                    saved = []
            current_label = _child_summary(node, saved, guild) if saved else ""
            return build_grouped_region_view(
                node, regions, current_label,
                on_region_pick, on_region_back, back_label, is_premium=is_premium,
            )

        async def _build_items_layout() -> discord.ui.LayoutView:
            try:
                items = list(node.group_get_items(state["region"])) if node.group_get_items else []
            except Exception as e:
                logger.exception(f"Failed to load group items for {node.key}: {e}")
                items = []
            total = len(items)
            total_pages = max(1, (total + page_size - 1) // page_size)
            state["page"] = max(0, min(state["page"], total_pages - 1))
            start = state["page"] * page_size
            page_items = items[start:start + page_size]
            return build_paginated_list_view(
                node, page_items, state["page"], total, guild,
                on_item_prev, on_item_next, on_item_pick, on_item_back,
                back_label="Back", is_premium=is_premium,
            )

        async def on_region_pick(pick_interaction: discord.Interaction, region: str):
            state["region"] = region
            state["page"] = 0
            await self._draw(pick_interaction.response.edit_message, self._rebind_session_view(session, await _build_items_layout()), session=session, interaction=pick_interaction)

        async def on_region_back(back_interaction: discord.Interaction):
            if parent_node:
                await self._ack_navigation(back_interaction, parent_node)
                await self._navigate_to(
                    back_interaction, parent_node, guild,
                    parent_node=grandparent_node, edit=True,
                    refresh_parent=refresh_parent, session=session,
                )
            else:
                await self._draw(
                    back_interaction.response.edit_message,
                    create_empty_layout(f"{node.label} configuration closed."),
                    session=session, interaction=back_interaction,
                )

        async def on_item_prev(prev_interaction: discord.Interaction):
            state["page"] = max(0, state["page"] - 1)
            await self._draw(prev_interaction.response.edit_message, self._rebind_session_view(session, await _build_items_layout()), session=session, interaction=prev_interaction)

        async def on_item_next(next_interaction: discord.Interaction):
            state["page"] += 1
            await self._draw(next_interaction.response.edit_message, self._rebind_session_view(session, await _build_items_layout()), session=session, interaction=next_interaction)

        async def on_item_back(back_interaction: discord.Interaction):
            # Back from the item step returns to the group-picker step.
            state["region"] = None
            state["page"] = 0
            await self._draw(back_interaction.response.edit_message, self._rebind_session_view(session, await _build_region_layout()), session=session, interaction=back_interaction)

        async def on_item_pick(pick_interaction: discord.Interaction, value: str):
            if not self._check_cooldown(pick_interaction.user.id, node.key, guild.id):
                await pick_interaction.response.send_message(
                    view=build_notice_layout("Slow Down", "Saving too quickly - please wait a moment."),
                    ephemeral=True,
                )
                return
            await pick_interaction.response.defer(ephemeral=True)
            # Round E3: the lock's backstop on this write path.
            locked_view = await lock_save_refusal(node, parent_node, guild, [value])
            if locked_view is not None:
                await pick_interaction.followup.send(view=locked_view, ephemeral=True)
                return
            old_vals = list(await node.get_values(guild.id)) if node.get_values else []
            save_crashed = False
            try:
                success = await node.set_values(guild.id, [value])
            except Exception as e:
                logger.exception(f"grouped_paginated_select save failed for {node.key} ({value}): {e}")
                success = False
                save_crashed = True

            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {pick_interaction.user} updated {node.key} in guild {guild.id}")
                await self._audit(
                    pick_interaction, guild.id, node,
                    old_value=old_vals, new_value=[value],
                    action="set", parent_node=parent_node,
                )
                # Return to the parent menu so the overview reflects the new value.
                if parent_node:
                    await self._navigate_to(
                        pick_interaction, parent_node, guild,
                        parent_node=grandparent_node, edit=True,
                        refresh_parent=refresh_parent, session=session,
                    )
                else:
                    try:
                        await self._draw(pick_interaction.edit_original_response, self._rebind_session_view(session, await _build_region_layout()), session=session, interaction=pick_interaction)
                    except discord.HTTPException as e:
                        # Best-effort UI refresh: the original response may be gone/expired.
                        logger.debug(
                            "Skipping grouped region refresh for %s in guild %s due to HTTPException: %s",
                            node.key,
                            guild.id,
                            e,
                        )
                if refresh_parent:
                    await refresh_parent()
            else:
                pick_body = f"Failed to save **{node.label}**."
                if save_crashed:
                    pick_body = with_support_line(pick_body)
                await pick_interaction.followup.send(
                    view=build_notice_layout("Failed to save", pick_body),
                    ephemeral=True,
                )

        layout = await _build_region_layout()
        if session:
            session.register_view(layout)
        await self._send_or_edit(interaction, layout, edit)

    # -- Inline modal (child of menu) ------------------------------------------

    async def _handle_inline_modal(
        self, sel_interaction, child, parent_menu, guild,
        *,
        rebuild: Callable[[], Awaitable[discord.ui.LayoutView]],
        refresh_parent: Callable[[], Awaitable[None]] | None = None,
        session=None,
    ):
        """Handle a modal_input child selected from a menu dropdown.

        ``rebuild`` is the calling menu's own page builder (the one its toggle
        redraw uses), so the page drawn after a save or clear is the same page
        the menu draws itself: toggle and status, breadcrumb, Back/Done label and
        live description included.
        """
        current_str = ""
        if child.get_values:
            try:
                vals = list(await child.get_values(guild.id))
                current_str = str(vals[0]) if vals else ""
            except Exception:
                pass  # Non-critical; modal works without pre-filled value

        async def on_modal_submit(modal_interaction: discord.Interaction, raw_value: str):
            # Empty → clear
            if not raw_value and child.clear_values:
                if not self._check_cooldown(sel_interaction.user.id, child.key, guild.id):
                    await modal_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                        ephemeral=True,
                    )
                    return
                await modal_interaction.response.defer(ephemeral=True)
                # Round E3: an emptied field is a clear, never refused by a lock.
                locked_view = await lock_save_refusal(child, parent_menu, guild, clearing=True)
                if locked_view is not None:
                    await modal_interaction.followup.send(view=locked_view, ephemeral=True)
                    return
                refused_view = await clear_refusal(child, modal_interaction, guild)
                if refused_view is not None:
                    await modal_interaction.followup.send(view=refused_view, ephemeral=True)
                    return
                old_vals = list(await child.get_values(guild.id)) if child.get_values else []
                success = await child.clear_values(guild.id)
                if success:
                    await self._audit(
                        modal_interaction, guild.id, child,
                        old_value=old_vals, new_value=[],
                        action="clear", parent_node=parent_menu,
                    )
            else:
                # Validate
                if child.modal_validator:
                    ok, value, error = child.modal_validator(raw_value)
                    if not ok:
                        # Discord forbids responding to a MODAL_SUBMIT interaction with
                        # another modal, so surface the error as an ephemeral notice and
                        # let the user re-open the field from the menu to try again.
                        await modal_interaction.response.send_message(
                            view=build_notice_layout("Invalid Input", error or "Please try again."),
                            ephemeral=True,
                        )
                        return
                else:
                    value = raw_value

                # The node's submit gate (opt-in): the state at the moment of the save,
                # judged before the cooldown and the write (pre_check ran only when the
                # form was opened). Refused like the validator, as an ephemeral notice.
                if child.submit_check is not None:
                    refused_view = await child.submit_check(modal_interaction, guild.id, value)
                    if refused_view is not None:
                        await modal_interaction.response.send_message(view=refused_view, ephemeral=True)
                        return

                if not self._check_cooldown(sel_interaction.user.id, child.key, guild.id):
                    await modal_interaction.response.send_message(
                        view=build_notice_layout("Slow Down", "Saving too quickly, please wait a moment."),
                        ephemeral=True,
                    )
                    return
                await modal_interaction.response.defer(ephemeral=True)
                # Round E3: the lock's backstop on this write path (a form opened while
                # the feature was on and sent after it was switched off).
                locked_view = await lock_save_refusal(child, parent_menu, guild, [value])
                if locked_view is not None:
                    await modal_interaction.followup.send(view=locked_view, ephemeral=True)
                    return
                old_vals = list(await child.get_values(guild.id)) if child.get_values else []
                try:
                    success = await child.set_values(guild.id, [value])
                except Exception as save_exc:
                    logger.exception("Inline modal save failed for %s", child.key)
                    await modal_interaction.followup.send(
                        view=build_failure_notice_layout(
                            "Failed to save",
                            f"Could not save **{child.label}**.",
                        ),
                        ephemeral=True,
                    )
                    return
                if success:
                    await self._audit(
                        modal_interaction, guild.id, child,
                        old_value=old_vals, new_value=[value],
                        action="set", parent_node=parent_menu,
                    )

            if success:
                self._invalidate_guild_caches(guild.id)
                logger.info(f"Admin {sel_interaction.user} updated {child.key} in guild {guild.id}")
                # Refresh parent menu view (the menu's own builder)
                new_layout = await rebuild()
                try:
                    await self._draw(sel_interaction.edit_original_response, self._rebind_session_view(session, new_layout), session=session, interaction=sel_interaction)
                except discord.HTTPException as http_exc:
                    logger.warning("Could not refresh inline-modal parent menu: %s", http_exc)
                # Refresh message 1 navigation if needed
                if refresh_parent:
                    await refresh_parent()
            else:
                await modal_interaction.followup.send(
                    view=build_notice_layout(
                        "Failed to update", f"Could not update **{child.label}**.",
                    ),
                    ephemeral=True,
                )

        modal = PanelInputModal(
            title=child.modal_title or f"Set {child.label}",
            label=child.modal_label or child.label,
            placeholder=child.modal_placeholder or "",
            min_length=child.modal_min_length,
            max_length=child.modal_max_length,
            default=current_str,
            on_submit_callback=on_modal_submit,
            paragraph=child.modal_paragraph,
            required=child.modal_required,
        )
        await sel_interaction.response.send_modal(modal)

    # -- Summary & Lock Computation --------------------------------------------

    async def _gather_deep_summaries(
        self, root: PanelNode, guild_id: int, guild: discord.Guild,
    ) -> dict[str, dict[str, str | dict[str, str]]]:
        """Gather human-readable summaries for every leaf node across all categories.

        Returns {cat_key: {child_key: summary_str | {sub_key: summary_str}}}
        Used by the overview (message 1) to show full server config detail.
        """
        result: dict[str, dict[str, str | dict[str, str]]] = {}
        for cat_key, cat_node in root.children.items():
            cat_data: dict[str, str | dict[str, str]] = {}
            # A childless top-level node (a direct leaf or action on the root)
            # has no children to summarize - summarize the node ITSELF under
            # the "__self__" sentinel so the overview can show its state
            # instead of a bare label. Honors summary_builder via _leaf_summary.
            if not cat_node.children and cat_node.kind != "menu":
                # A node with no value to show (a screen or a command) keeps its bare
                # label; a setting that is merely unset says so.
                summary = await self._leaf_summary(cat_node, guild_id, guild, no_value="")
                if summary:
                    cat_data["__self__"] = summary
                result[cat_key] = cat_data
                continue
            for child_key, child_node in cat_node.children.items():
                if child_node.kind == "menu":
                    # Pure feature-toggle menu (a switch with no sub-settings):
                    # report its on/off state, never "Not set".
                    if child_node.toggle_get and not child_node.children:
                        try:
                            enabled = await child_node.toggle_get(guild_id)
                        except Exception:
                            enabled = None
                        cat_data[child_key] = (
                            ("Enabled" if enabled else "Disabled")
                            if enabled is not None
                            else NOT_SET
                        )
                        continue
                    # Sub-menu: gather each sub-child
                    sub_data: dict[str, str] = {}
                    for sub_key, sub_node in child_node.children.items():
                        sub_data[sub_key] = await self._leaf_summary(sub_node, guild_id, guild)
                    cat_data[child_key] = sub_data
                else:
                    cat_data[child_key] = await self._leaf_summary(child_node, guild_id, guild)
            result[cat_key] = cat_data
        return result

    async def _leaf_summary(
        self, node: PanelNode, guild_id: int, guild: discord.Guild, *, no_value: str = NOT_SET,
    ) -> str:
        """Produce a guild-aware summary string for a single leaf node. ``no_value`` is
        what a node answers that has no value to read, or whose read failed."""
        # A custom summary_builder wins here as it does in _gather_summaries, so the
        # overview (message 1) and the category menu (message 2) describe a node the
        # same way. This also decides "configured" for the category badge, which tests
        # the returned string against _UNSET_SUMMARIES - so a node whose value is not
        # renderable by the generic branches below (a bespoke action editor) needs its
        # builder honored here or it reads as unset no matter how it is configured.
        if node.summary_builder:
            try:
                text = await node.summary_builder(guild_id)
            except Exception:
                text = None
            if text is not None:
                return text

        if node.kind == "paginated_list":
            count = await self._paginated_list_count(node, guild_id)
            return f"{count} item(s)" if count else EMPTY

        if node.kind == "dict_editor" and node.dict_get_values:
            # Dict editors have dict_get_values, not get_values - without this
            # branch they read "Not set" forever regardless of content.
            try:
                entries = await node.dict_get_values(guild_id) or {}
            except Exception:
                entries = {}
            n = len(entries)
            return f"{n} entr{'y' if n == 1 else 'ies'}" if n else NOT_SET

        if not node.get_values:
            return no_value
        try:
            vals = list(await node.get_values(guild_id))
        except Exception:
            return no_value

        if not vals:
            return NOT_SET

        if node.kind == "channel_select":
            names = []
            for cid in vals:
                ch = guild.get_channel(int(cid))
                names.append(ch.mention if ch else f"Unknown ({cid})")
            return ", ".join(names)

        if node.kind == "role_select":
            names = []
            for rid in vals:
                role = guild.get_role(int(rid))
                # The overview renders this as markdown.
                names.append(f"@{discord.utils.escape_markdown(role.name)}" if role
                             else f"Unknown ({rid})")
            return ", ".join(names)

        if node.kind == "option_select":
            # A multi-select stores several values; naming only the first made
            # "Enabled Bots: Disboard" read as one bot when three were ticked.
            if len(vals) > 1:
                return ", ".join(_option_label(node, str(v)) for v in vals)
            default_val = _get_default_option_value(node)
            label = _option_label(node, str(vals[0]))
            if default_val is not None and str(vals[0]) == default_val:
                return f"{label} (Default)"
            return label

        if node.kind in ("modal_input", "dual_modal_input"):
            return str(vals[0]) if vals[0] else NOT_SET

        if node.kind == "mentionable_select":
            return _child_summary(node, vals, guild)

        return _child_summary(node, vals)

    async def _gather_toggle_states(
        self, root: PanelNode, guild_id: int,
    ) -> dict[str, bool | None]:
        """Collect toggle states for all categories."""
        states: dict[str, bool | None] = {}
        for key, child in root.children.items():
            if child.toggle_get:
                states[key] = await child.toggle_get(guild_id)
            else:
                states[key] = None
        return states

    async def _gather_summaries(self, node: PanelNode, guild_id: int, *,
                                skip=()) -> dict[str, list]:
        """Fetch current values for all children of a menu node. ``skip`` (round F1,
        2026-12-23): child keys not read at all (hidden while their feature is off; the
        page does not draw them)."""
        summary_map: dict[str, list] = {}
        for key, child in node.children.items():
            if key in skip:
                continue
            # Custom overview summary: precompute the text and carry it through
            # the summary map behind a sentinel _child_summary renders verbatim.
            if child.summary_builder:
                try:
                    text = await child.summary_builder(guild_id)
                except Exception:
                    text = None
                if text is not None:
                    summary_map[key] = [f"__summary__:{text}"]
                    continue
            if child.kind == "paginated_list":
                count = await self._paginated_list_count(child, guild_id)
                summary_map[key] = ["x"] * count
                continue
            if child.kind == "dict_editor" and child.dict_get_values:
                # Dict editors expose dict_get_values, not get_values - without
                # this branch the menu row reads "Not set" forever.
                try:
                    entries = await child.dict_get_values(guild_id) or {}
                except Exception:
                    entries = {}
                n = len(entries)
                text = f"{n} entr{'y' if n == 1 else 'ies'}" if n else NOT_SET
                summary_map[key] = [f"__summary__:{text}"]
                continue
            if child.get_values:
                try:
                    summary_map[key] = list(await child.get_values(guild_id))
                except Exception:
                    summary_map[key] = []
            elif child.kind == "menu":
                # A menu that exists purely to host a feature toggle (no
                # sub-settings) is summarized by its on/off state, never
                # "Not set" - a toggle is always enabled or disabled.
                if child.toggle_get and not child.children:
                    try:
                        enabled = await child.toggle_get(guild_id)
                    except Exception:
                        enabled = None
                    if enabled is not None:
                        summary_map[key] = ["__toggle_on__" if enabled else "__toggle_off__"]
                        continue
                # Recursively check sub-children to count customized settings
                customized = []
                has_stored_value = False
                for sub_key, sub_child in child.children.items():
                    if not sub_child.get_values:
                        continue
                    try:
                        vals = list(await sub_child.get_values(guild_id))
                    except Exception:
                        continue
                    if not vals:
                        continue
                    has_stored_value = True
                    if sub_child.kind == "option_select":
                        default_val = _get_default_option_value(sub_child)
                        if default_val is not None and len(vals) == 1 and str(vals[0]) == default_val:
                            continue  # still default, don't count as customized
                    customized.append(sub_key)

                # Single-child menus: show the value label directly
                if len(child.children) == 1:
                    only_child = next(iter(child.children.values()))
                    if only_child.kind == "option_select" and only_child.get_values:
                        try:
                            vals = list(await only_child.get_values(guild_id))
                        except Exception:
                            vals = []
                        if vals:
                            label = _option_label(only_child, str(vals[0]))
                            default_val = _get_default_option_value(only_child)
                            if default_val is not None and str(vals[0]) == default_val:
                                summary_map[key] = [f"Default ({label})"]
                            else:
                                summary_map[key] = [label]
                            continue
                    elif customized and only_child.kind != "action":
                        # Any other kind: hand on what that child's own row is drawn
                        # from, so this row reads the same (a name, a text, a count).
                        (own,) = (await self._gather_summaries(child, guild_id)).values()
                        summary_map[key] = [ONLY_CHILD_VALUES, *own]
                        continue

                if customized:
                    summary_map[key] = customized
                elif has_stored_value:
                    # All stored values match defaults - mark as configured
                    summary_map[key] = ["__defaults__"]
                else:
                    summary_map[key] = []
            else:
                summary_map[key] = []
        return summary_map

    @staticmethod
    async def _paginated_list_count(node: PanelNode, guild_id: int) -> int:
        """Item count for a paginated_list node (efficient list_count, else len)."""
        try:
            if node.list_count is not None:
                return int(await node.list_count(guild_id))
            if node.list_get_items is not None:
                return len(list(await node.list_get_items(guild_id)))
        except Exception:
            return 0
        return 0

    async def _compute_locked_keys(self, node: PanelNode, guild_id: int, *,
                                   lock_page=None) -> set[str]:
        """Compute which children of a menu node should be locked: the node's own
        ``locked_children``, plus (round E1, 2026-12-22, opt-in) the children its
        ``permission_lock`` covers while that master switch is off
        (``locked_child_keys``; nothing is read for a node without the field).
        ``lock_page`` (round F1, 2026-12-23): the draw's ``lock_page_for`` answer, so
        the lock is not read again (its ``locked`` leaves out hidden children)."""
        locked: set[str] = set()
        if node.locked_children:
            locked = set(await node.locked_children(guild_id))
        if getattr(node, "permission_lock", None):
            if lock_page is not None:
                locked |= set(lock_page.locked)
            else:
                locked |= await locked_child_keys(node, guild_id)
        return locked

    async def _lock_page(self, node: PanelNode, guild: discord.Guild):
        """The draw's ``LockPage`` for ``node`` (``lock_page_for``, round F1, 2026-12-23),
        or ``NO_LOCK_PAGE`` for a node without ``permission_lock`` (nothing read)."""
        if not getattr(node, "permission_lock", None):
            return NO_LOCK_PAGE
        return await lock_page_for(node, guild)

    async def _child_closed(self, menu: PanelNode, child_key: str, guild: discord.Guild) -> bool:
        """Whether ``child_key`` may not be drawn open on ``menu`` now (a gate before an
        inline picker is drawn open without a fresh pick): locked by the menu's older
        ``locked_children``, or by its ``permission_lock`` (locked, or hidden while the
        feature is off: ``lock_closes_child``, which reads only that child). The same
        answer as ``child_key in _compute_locked_keys(...)`` for a bot that does not
        hide (round F1, 2026-12-23)."""
        if menu.locked_children and child_key in set(await menu.locked_children(guild.id)):
            return True
        if getattr(menu, "permission_lock", None):
            return await lock_closes_child(menu, child_key, guild)
        return False

    @staticmethod
    async def _hidden_pick_reason(node: PanelNode, child_key: str, guild: discord.Guild) -> str | None:
        """The lock text when ``child_key`` is hidden on ``node`` now (round F1,
        2026-12-23, opt-in ``PERMISSION_LOCK_HIDES``): a pick from a page drawn before
        the feature was switched off. None otherwise; nothing is read for a node without
        ``permission_lock`` or a bot that did not opt in."""
        if not getattr(node, "permission_lock", None):
            return None
        return await hidden_pick_text(node, child_key, guild)

    @staticmethod
    async def _lock_reason(node: PanelNode, child_key: str, guild_id: int) -> str:
        """The notice text for a locked child: its ``permission_lock`` text when that lock
        covers it (round E1), else the node's ``lock_reason`` or the engine's default."""
        if getattr(node, "permission_lock", None):
            reason = await lock_reason_for(node, child_key, guild_id)
            if reason:
                return reason
        return node.lock_reason or (
            "Required settings must be configured before "
            "accessing this option."
        )

    # -- Helpers ---------------------------------------------------------------

    def _rebind_session_view(self, session, view):
        """Re-bind a freshly rebuilt panel view to the PanelSession, and reset the
        shared idle timer. A newly built LayoutView otherwise keeps discord's default
        300s timeout and an unwrapped interaction_check, so after any in-place rebuild
        the author lock is lost and the view expires on its own 300s clock instead of
        the session's. Returns the (now registered) view so it can be wrapped inline
        around an ``edit(view=...)`` call. No-op when there is no active session."""
        if session is not None:
            session.register_view(view)
            session.touch()
        return view

    # Discord drops a press it has not seen answered within 3 seconds ("This
    # interaction failed", error 10062 on the late answer). An answer later than
    # this is logged at WARNING so a report can be checked against numbers.
    SLOW_ANSWER_SECONDS = 2.0

    @staticmethod
    def _log_answer_time(interaction: discord.Interaction, where: str) -> None:
        """Log how long the press waited for its answer, measured as it is sent.

        WARNING above ``SLOW_ANSWER_SECONDS``, DEBUG otherwise. ``where`` names the
        node key or screen. Never raises: it runs on the answer path."""
        try:
            created = getattr(interaction, "created_at", None)
            if created is None:
                return
            waited = float((discord.utils.utcnow() - created).total_seconds())
            guild_id = getattr(interaction, "guild_id", None)
            if waited > AdminCog.SLOW_ANSWER_SECONDS:
                logger.warning(
                    "Admin panel answered %s in guild %s after %.2fs", where, guild_id, waited,
                )
            else:
                logger.debug(
                    "Admin panel answered %s in guild %s after %.2fs", where, guild_id, waited,
                )
        except Exception:
            return

    async def _ack(self, interaction: discord.Interaction, where: str) -> None:
        """Acknowledge a press whose answer is a redraw of the message it sits on.

        A component interaction's ``defer()`` is a deferred message update: no
        loading state, nothing posted. The redraw then goes through
        ``edit_original_response`` and notices through ``followup``. A no-op on an
        interaction that is already answered."""
        if interaction.response.is_done():
            return
        self._log_answer_time(interaction, where)
        await interaction.response.defer()

    async def _ack_navigation(self, interaction: discord.Interaction, target: PanelNode) -> None:
        """``_ack`` before ``_navigate_to(target, edit=True)``, unless ``target``'s
        kind answers the press itself (``_ANSWERS_ITSELF_KINDS``)."""
        if target.kind not in _ANSWERS_ITSELF_KINDS:
            await self._ack(interaction, target.key)

    async def _toggle_refusal(
        self, node: PanelNode, guild: discord.Guild, new_state: bool,
    ) -> discord.ui.LayoutView | None:
        """The notice refusing a toggle press, or None to let it through.

        Asks the node's optional ``toggle_guard`` (async (guild_id, new_state) ->
        reason or None). A reason is shown as is and nothing is written. A guard
        that fails refuses with the engine's failure notice, since the switch
        could not be checked.

        Then, for a menu that opted in with ``enforce_permissions``, switching ON
        is refused while the bot is missing a permission its stored settings
        need (``feature_permission_problems``). Switching off is never refused
        for permissions. A check that fails refuses the same way a failing guard
        does.

        A menu whose ``permission_feature`` the bot's permission manifest declares
        is checked through the manifest instead (``feature_switch_on_refusal``:
        the core's text and the Grant permissions link); its
        ``enforce_permissions`` is then not read.

        Round E3 (2026-12-22, opt-in, both read the manifest only): switching ON a
        toggle whose switch a ``SettingsLock`` covers is refused "Setting Locked" while
        that lock's master switch is off (``toggle_lock_refusal``, the dashboard's
        rule; switching off is never refused), and a menu whose Enable sets its own
        ``permission_switch`` (no feature) is judged as that switch's option was
        (``menu_switch_refusal``)."""
        if node.toggle_guard is not None:
            try:
                reason = await node.toggle_guard(guild.id, new_state)
            except Exception:
                logger.exception("toggle_guard failed for %s", node.key)
                return build_failure_notice_layout(
                    "Failed to update", f"Could not update **{node.label}**.",
                )
            if reason:
                return build_notice_layout("Cannot Enable" if new_state else "Cannot Disable", reason)
        if new_state:
            locked = await toggle_lock_refusal(node, guild)
            if locked is not None:
                return locked
        feature = node_feature(node)
        if feature is not None:
            if not new_state:
                return None
            return await feature_switch_on_refusal(self, node, feature, guild)
        if new_state and getattr(node, "permission_switch", None) and node.kind == "menu":
            refusal = await menu_switch_refusal(self, node, guild)
            if refusal is not None:
                return refusal
        if new_state and node.enforce_permissions:
            try:
                problems = await feature_permission_problems(node, guild)
            except Exception:
                logger.exception("permission check failed for %s", node.key)
                return build_failure_notice_layout(
                    "Failed to update", f"Could not update **{node.label}**.",
                )
            if problems:
                # The grant link (opted-in bots only) for what is missing server-wide.
                return await _grant_notice(
                    self, guild, "Cannot Enable", join_permission_problems(problems),
                    lambda: feature_missing_permissions(node, guild),
                )
        return None

    @staticmethod
    async def _permission_warning(
        node: PanelNode, guild: discord.Guild, toggle_state: bool | None,
    ) -> str | None:
        """The warning text for an ``enforce_permissions`` menu page, or None.

        Shown only while the feature is on (or has no switch): a feature that is
        off is told at the Enable press instead. A check that fails draws no
        warning, so a page is never lost to it."""
        if not node.enforce_permissions or toggle_state is False:
            return None
        try:
            problems = await feature_permission_problems(node, guild)
        except Exception:
            logger.exception("permission warning failed for %s", node.key)
            return None
        return join_permission_problems(problems) or None

    async def _permission_note(
        self, node: PanelNode, guild: discord.Guild, toggle_state: bool | None, *,
        lock_page=None,
    ) -> dict:
        """The ``build_menu_view`` keywords for a menu page's "Missing permissions"
        note: ``permission_warning`` (``_permission_warning``), plus the grant
        sentence and ``permission_grant_url`` when the bot opted in to grant links
        and a missing permission can be granted server-wide. Without a warning or a
        link this is exactly ``{"permission_warning": _permission_warning(...)}``.

        A menu whose ``permission_feature`` the bot's permission manifest declares
        gets its note from the manifest instead (``feature_page_note``), which may
        add ``permission_notices``: its warnings and its open runtime incident.

        A menu WITHOUT ``permission_feature`` that names
        ``permission_incident_features`` keeps the older note and gets those
        features' open incidents as ``permission_notices``
        (``related_incident_notices``, 2026-12-21); without the field nothing more
        is read or drawn.

        Round F1 (2026-12-23, opt-in ``PERMISSION_LOCK_HIDES``): ``hidden_keys``, the
        children hidden while the feature is off (only when one is), and no lock words or
        per-option readiness note for a hidden child. ``lock_page`` is the draw's
        ``lock_page_for`` answer; without it the lock is read here, once."""
        # Through the class: callers (and tests) may pass a stand-in for ``self``.
        note = await AdminCog._older_permission_note(self, node, guild, toggle_state)
        # Round F2 (2026-12-23, a manifest declaring ``saved_never_blocks``): a toggled
        # menu without a feature of its own says, once on, what its switched-on parts
        # still lack (``switch_page_note``). Nothing for any other menu or bot.
        note = await switch_page_note(self, node, guild, toggle_state, note)
        # Round E1 (2026-12-22, opt-in): readiness before the press and pending notes
        # (``PERMISSION_READINESS``), and the lock's own dropdown words
        # (``permission_lock``). Without either the note is exactly the older one.
        # Round E3: the words are per child the lock covers (``lock_descriptions``), so
        # a child locked by the older ``locked_children`` keeps its own, and one that
        # can still be switched off or cleared says so. Round F1: read once
        # (``lock_page_for``) for the words, the locked keys and the hidden keys.
        if getattr(node, "permission_lock", None):
            page = lock_page if lock_page is not None else await lock_page_for(node, guild)
            if page.descriptions:
                note["lock_descriptions"] = dict(page.descriptions)
            if page.hidden:
                note["hidden_keys"] = list(page.hidden)
            locked = set(page.locked) | set(page.hidden)
        else:
            locked = set()
        note = await readiness_note(self, node, guild, toggle_state, note, locked=locked)
        # Round F2: an on/off option switched on says what the bot still lacks for it.
        note = await switched_on_option_notes(self, node, guild, note, hidden=locked)
        # Round E3: a toggle whose switch a lock covers is greyed out while off and
        # locked, with the lock line under the page (the press is refused the same way).
        if toggle_state is False and node.toggle_set is not None:
            lock_text = await toggle_lock_text(node, guild.id)
            if lock_text is not None:
                note = dict(note)
                note["toggle_disabled"] = True
                note["permission_notices"] = [*(note.get("permission_notices") or []),
                                              (f"**{LOCKED_TITLE}**\n\n{lock_text}", None)]
        return note

    async def _older_permission_note(
        self, node: PanelNode, guild: discord.Guild, toggle_state: bool | None,
    ) -> dict:
        """The page note before round E1 (``_permission_note``'s first step)."""
        feature = node_feature(node)
        if feature is not None:
            return await feature_page_note(self, node, feature, guild, toggle_state)
        warning = await self._permission_warning(node, guild, toggle_state)
        if warning is None:
            note: dict = {"permission_warning": None}
        else:
            url = await _grant_link(self, guild, lambda: feature_missing_permissions(node, guild))
            if url is None:
                note = {"permission_warning": warning}
            else:
                note = {
                    "permission_warning": with_grant_sentence(warning),
                    "permission_grant_url": url,
                }
        related = await related_incident_notices(self, node, guild)
        if related:
            note["permission_notices"] = related
        return note

    @staticmethod
    async def _run_toggle_callback(node: PanelNode, guild: discord.Guild, enabled: bool) -> bool:
        """Run the node's ``on_toggle_callback`` after a saved toggle. True when it
        raised: the switch is already saved, so the page is still redrawn and the
        admin gets ``_send_toggle_callback_failure`` instead of no answer."""
        if not node.on_toggle_callback:
            return False
        try:
            await node.on_toggle_callback(guild, enabled)
        except Exception:
            logger.exception("on_toggle_callback failed for %s", node.key)
            return True
        return False

    @staticmethod
    async def _send_toggle_callback_failure(
        interaction: discord.Interaction, node: PanelNode, enabled: bool,
    ) -> None:
        """The notice for a toggle whose switch saved but whose callback failed."""
        await interaction.followup.send(
            view=build_failure_notice_layout(
                "Something went wrong",
                f"**{node.label}** is now {'on' if enabled else 'off'}, but part of the "
                "change did not finish.",
            ),
            ephemeral=True,
        )

    def _check_cooldown(self, user_id: int, node_key: str, guild_id: int = None) -> bool:
        """Check and set autosave cooldown. Returns True if allowed.

        Scoped by ``(guild_id, user_id, node_key)`` so the same user acting on the
        same node in two different guilds does not share one cooldown window."""
        rl_key = (guild_id, user_id, node_key)
        now = time.monotonic()
        if now - self._autosave_cooldowns.get(rl_key, 0.0) < self.AUTOSAVE_COOLDOWN:
            return False
        self._autosave_cooldowns[rl_key] = now
        # Prune stale entries
        cutoff = now - 60.0
        self._autosave_cooldowns = {
            k: v for k, v in self._autosave_cooldowns.items() if v > cutoff
        }
        return True

    async def _draw(
        self,
        send: Callable[..., Awaitable],
        view: discord.ui.LayoutView,
        *,
        session=None,
        interaction: discord.Interaction | None = None,
        screen: str = "msg2",
        tracker=None,
        new_message: bool = False,
        **send_kwargs,
    ):
        """Draw a panel screen: ``send(view=view, **send_kwargs)``, where ``send`` is the
        discord.py send or edit method of the message being drawn.

        Every panel draw goes through here so a node's ``picture`` follows the screen
        (see ``ScreenPicture``): drawn through the tracker of that message, message 1
        (``screen="msg1"``) or message 2 (the default), or ``tracker`` when the caller
        holds a specific one (the message 2 being closed after a new one opened).
        ``interaction`` is what Attach Files is read from. ``new_message`` marks a send
        that creates the message. Without a session, or a session that tracks no
        pictures, this is exactly ``send(view=view, **send_kwargs)``.
        """
        if tracker is None and session is not None:
            tracker = getattr(session, f"{screen}_picture", None)
        if tracker is None:
            return await send(view=view, **send_kwargs)
        return await tracker.draw(
            send, view, interaction=interaction, new_message=new_message, **send_kwargs,
        )

    async def _send_or_edit(
        self,
        interaction: discord.Interaction,
        layout: discord.ui.LayoutView,
        edit: bool,
    ) -> None:
        """Send a new followup message (message 2) or edit the current one.

        The draw keeps a node's picture right (see ``_draw``) through the panel
        session: the one ``layout`` was registered with (``PanelSession.register_view``
        marks the view), else, for a layout an action handler built and did not
        register, the session of the panel that started the handler while the engine
        is awaiting it. With neither this is the plain draw it always was."""
        session = getattr(layout, PANEL_SESSION_ATTR, None) or _ACTION_SESSION.get()
        if not interaction.response.is_done():
            self._log_answer_time(interaction, "message 2 draw")
        try:
            if interaction.response.is_done():
                if edit:
                    await self._draw(interaction.edit_original_response, layout, session=session, interaction=interaction)
                else:
                    await self._draw(
                        interaction.followup.send, layout,
                        session=session, interaction=interaction, new_message=True, ephemeral=True,
                    )
            elif edit:
                await self._draw(interaction.response.edit_message, layout, session=session, interaction=interaction)
            else:
                await self._draw(
                    interaction.response.send_message, layout,
                    session=session, interaction=interaction, new_message=True, ephemeral=True,
                )
        except discord.HTTPException as http_exc:
            logger.warning("Could not send/edit msg2 layout: %s", http_exc)


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminCog(bot))
    logger.info("AdminCog loaded")
