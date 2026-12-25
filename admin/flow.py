# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
admin_engine - shared plumbing for bespoke ``action``-node flows (``PanelFlow``).

Moved into the engine 2026-12-20 from TheCodex's bot-owned
``admin/actions/panel_flow.py`` (the fleet permission system, vault
``02 - EmpireSystems/Permission System Design.md`` section 3), keeping every behaviour it
had, so every bot gets it instead of re-deriving it. TheCodex keeps its own copy until it
adopts this one.

Some admin-panel entries have a UI that does not fit the engine's generic leaf contract
(``get_values`` / ``set_values`` over a single value), so they are ``action`` nodes driven
by a hand-written flow. Every one of those needs the same bookkeeping, and getting any of
it wrong is a subtle, user-visible bug:

* render into message 2 **while keeping the view bound to the panel session** - a freshly
  built LayoutView otherwise loses the author lock and runs on its own 300s timeout
  instead of the session's shared idle timer;
* respond exactly once per interaction (Discord allows one response, then followups);
* gate repeat writes behind the cog's autosave cooldown;
* re-check panel access on a form submit, which the session does not see;
* invalidate the guild's caches after a write;
* record the write in the audit log against the admin who made it;
* refresh the message-1 overview so its summary line stops being stale.

``PanelFlow`` holds that plumbing so each feature flow only contains its own screens.
Subclasses set ``node_key`` (the cooldown / rate-limit key) and ``audit_section`` (the
section label used in audit entries), then implement their screens on top.

Permission refusals (added with the move): ``verdict_for`` checks one feature of the bot's
permission manifest, and ``refuse`` / ``notice_for`` turn its verdict into a notice that
always carries the verdict's text and, for anything missing server-wide, the Grant
permissions link, so a flow cannot show a refusal without naming what to grant. The older
``missing=`` form of ``_notice`` / ``_refresh_then_notice`` is kept as it was.

Import it from the vendored package: ``from admin.flow import PanelFlow``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Optional

import discord

from .auth import ensure_panel_access
from .permission_checks import (
    FEATURE_INCIDENT_TITLE,
    FEATURE_WARNINGS_TITLE,
    PENDING_TITLE,
    clear_setting_change_incidents,
    clear_switch_off_incidents,
    cog_client_id,
    feature_pending_texts,
    feature_switch_on_verdict,
    feature_verdict,
    grant_permissions_url,
    permission_grant_links_enabled,
    saved_never_blocks,
    setting_hidden,
    setting_lock_text,
    switch_ready_block,
    verdict_grant_link,
    verdict_notice,
    with_grant_sentence,
)
from .views.base import AdminLayoutBuilder, build_failure_notice_layout, build_notice_layout
from .views.panel_engine import ActionContext, PanelNode

logger = logging.getLogger("PanelFlow")

#: The title ``refuse`` and ``notice_for`` use unless given one.
REFUSAL_TITLE = "Permission Issue"


class PanelFlow:
    """Base for a bespoke action-node flow. See module docstring."""

    #: Cooldown / rate-limit key; also the label used when logging.
    node_key: str = "panel_flow"
    #: Section recorded on audit entries for writes made through this flow.
    audit_section: str = ""

    def __init__(self, cog, guild: discord.Guild, ctx: ActionContext, node: PanelNode):
        self.cog = cog
        self.guild = guild
        self.ctx = ctx
        self.node = node

    # -- rendering ----------------------------------------------------------

    async def _render(self, interaction: discord.Interaction, layout: discord.ui.LayoutView) -> None:
        """Show a layout on message 2, keeping it bound to the panel session.

        Works whether or not the interaction has already been responded to: after a
        ``defer()`` the engine's ``_send_or_edit`` edits the original response instead
        of trying to respond twice.
        """
        bound = self.cog._rebind_session_view(self.ctx.session, layout)
        await self.cog._send_or_edit(interaction, bound, True)

    async def _render_via_modal(
        self, interaction: discord.Interaction, layout: discord.ui.LayoutView,
    ) -> None:
        """Re-render message 2 from a modal-submit interaction (UPDATE_MESSAGE).

        Valid because every modal in these flows is opened from a component sitting on
        message 2, so Discord accepts an update-message response to the submit.
        """
        bound = self.cog._rebind_session_view(self.ctx.session, layout)
        try:
            await interaction.response.edit_message(view=bound)
        except discord.HTTPException as exc:
            logger.warning("Could not refresh %s after modal submit: %s", self.node_key, exc)

    # -- responses ----------------------------------------------------------

    def _grant_url(self, missing) -> str | None:
        """The "Grant permissions" link for a refusal, or None.

        ``missing`` is a zero-argument callable returning the permission names behind
        the refusal (``channel_missing_permissions`` / ``role_missing_permissions`` of
        the same check). Called only when the bot opted in
        (``PERMISSION_GRANT_LINKS``) and its application id is known; a failure to list
        the names drops the link and never the refusal. None when nothing named is
        missing server-wide (a channel overwrite, which the refusal text explains)."""
        if missing is None or not permission_grant_links_enabled():
            return None
        client_id = getattr(getattr(self.cog, "bot", None), "application_id", None)
        if not client_id:
            return None
        try:
            return grant_permissions_url(self.guild, missing(), client_id)
        except Exception:
            logger.warning("Could not build a grant link for %s", self.node_key, exc_info=True)
            return None

    async def _send_ephemeral(self, interaction: discord.Interaction, view, what: str) -> None:
        """Send ``view`` privately, as the response or, once the interaction is
        answered, as a followup. ``what`` names it in the log on a failure."""
        try:
            if interaction.response.is_done():
                await interaction.followup.send(view=view, ephemeral=True)
            else:
                await interaction.response.send_message(view=view, ephemeral=True)
        except discord.HTTPException as exc:
            logger.warning("Could not deliver %s %s: %s", self.node_key, what, exc)

    async def _notice(
        self, interaction: discord.Interaction, title: str, body: str, *, missing=None,
    ) -> None:
        """Send an ephemeral notice, as a response or a followup as appropriate.

        ``missing`` (see ``_grant_url``) adds the grant sentence and a "Grant
        permissions" link button when the refusal is about a server-wide permission."""
        url = self._grant_url(missing)
        if url is None:
            view = build_notice_layout(title, body)
        else:
            view = build_notice_layout(title, with_grant_sentence(body), link_url=url)
        await self._send_ephemeral(interaction, view, "notice")

    async def _failure_notice(self, interaction: discord.Interaction, title: str, body: str) -> None:
        """``_notice`` for an UNEXPECTED failure (a write that did not go through):
        the same notice, ending with the support-server line. Never for a refusal."""
        view = build_failure_notice_layout(title, body)
        await self._send_ephemeral(interaction, view, "failure notice")

    async def _refresh_then_notice(
        self, interaction: discord.Interaction, title: str, body: str,
        layout: discord.ui.LayoutView, *, missing=None,
    ) -> None:
        """Re-render, then explain - for acting on data that has since changed.

        An interaction takes only one response, so the response goes to the refresh
        (which is what the admin needs to see) and the explanation follows up.
        ``missing`` is passed to ``_notice``.
        """
        await self._render(interaction, layout)
        await self._notice(interaction, title, body, missing=missing)

    # -- permission verdicts (the bot's permission manifest) -----------------

    async def verdict_for(self, feature_key: str, *, overrides: Optional[Mapping[str, Any]] = None):
        """The core's verdict for ``feature_key`` in this server: its stored settings,
        with ``overrides`` (dotted path -> the value about to be saved) laid over them.
        None when the bot has no permission manifest or the check could not run
        (logged); a caller treats None as "nothing to refuse"."""
        return await feature_verdict(feature_key, self.guild, overrides=overrides)

    async def switch_on_verdict(self, feature_key: str, path: str, value=True):
        """The verdict of switching the manifest switch at ``path`` on for ``feature_key``
        (round F2, 2026-12-23): ``verdict_for(feature_key, overrides={path: value})``, and for
        a manifest declaring ``saved_never_blocks`` only the switch's own needs, since a
        saved setting never prevents enabling (``feature_switch_on_verdict``); what a saved
        setting lacks is then shown on the screen once the feature is on
        (``readiness_notices``). None when the check could not run."""
        return await feature_switch_on_verdict(feature_key, path, self.guild, value)

    def notice_for(self, verdict, *, title: str = REFUSAL_TITLE, lead: Optional[str] = None) -> discord.ui.LayoutView:
        """The notice for a verdict: its text (its problems, or its warnings when
        nothing is refused), after ``lead`` when given, plus the grant sentence and a
        Grant permissions link button for what it lacks server-wide."""
        return verdict_notice(title, verdict, self.guild, cog_client_id(self.cog), lead=lead)

    def grant_link_for(self, verdict) -> Optional[str]:
        """The Grant permissions link ``notice_for`` would put on ``verdict``'s notice, for
        a flow screen that shows a verdict's text in its own layout and draws the link
        button itself (2026-12-21): what the verdict lacks server-wide, from the verdict,
        so the screen and its notices name one thing. None for None, when nothing in it is
        fixable by a grant, or when the bot's application id or role permissions cannot
        be known. Not gated on ``PERMISSION_GRANT_LINKS`` (a manifest is the opt-in)."""
        if verdict is None:
            return None
        return verdict_grant_link(verdict, self.guild, cog_client_id(self.cog))

    async def refuse(
        self, interaction: discord.Interaction, verdict, *,
        title: str = REFUSAL_TITLE, lead: Optional[str] = None,
        layout: Optional[discord.ui.LayoutView] = None,
    ) -> bool:
        """Send ``notice_for(verdict)`` privately when the verdict refuses anything.
        Returns True when it did (the caller stops), False when there was nothing to
        refuse (None, or only warnings).

        With ``layout`` the screen is re-rendered first and the refusal follows up,
        as ``_refresh_then_notice`` does (one response per interaction)."""
        if verdict is None or verdict.ok:
            return False
        if layout is not None:
            await self._render(interaction, layout)
        await self._send_ephemeral(interaction, self.notice_for(verdict, title=title, lead=lead), "refusal")
        return True

    # -- runtime incidents after a write (2026-12-21) ------------------------

    async def forget_changed_setting(self, setting: str, before, after) -> list:
        """After a write that went through: a CHANGED role or channel at manifest
        ``setting`` closes the runtime incidents of its features (each feature whose
        ``RoleNeed`` or ``ChannelNeed`` reads it, plus each naming it in ``cleared_by``;
        channels by owner ruling R2, 2026-12-21), as an engine picker's save does.
        ``before`` / ``after`` are compared as sets of ids. Returns the keys; never
        raises."""
        return await clear_setting_change_incidents(self.guild, setting, before, after)

    async def forget_switched_off(self, path: str, value) -> list:
        """After a write that went through: ``value`` saved at manifest switch ``path``
        closes the runtime incidents of every feature it switched off (except those that
        ``keep_incident_when_off``), as an engine switch save does. Nothing when ``value``
        is on. Returns the keys; never raises."""
        return await clear_switch_off_incidents(self.guild, path, value)

    # -- round E1: readiness, locks and pending notes (2026-12-22, opt-in) ------

    async def ready_block(self, path: str) -> Optional[tuple[str, Optional[str]]]:
        """``(text, grant link or None)`` when the manifest switch at ``path`` cannot be
        switched on now, judged before the press (the core's ``evaluate_switch_ready``),
        for a screen that greys out its Enable button and shows why. None when it can, or
        when the bot did not opt in with ``PERMISSION_READINESS``."""
        return await switch_ready_block(self.cog, path, self.guild)

    async def lock_text(self, setting: str, *, fail_closed: bool = False) -> Optional[str]:
        """The lock text when a manifest ``SettingsLock`` covers ``setting`` and its master
        switch is off, else None (``setting_lock_text``): a screen disables its picker and
        a handler refuses the write (``fail_closed=True`` there)."""
        return await setting_lock_text(setting, self.guild.id, fail_closed=fail_closed)

    async def setting_hidden(self, setting: str) -> bool:
        """Round F1 (2026-12-23, opt-in ``PERMISSION_LOCK_HIDES``): whether a screen leaves
        out the picker and setting controls of manifest ``setting`` now, because its
        feature is off (``permission_checks.setting_hidden``: a ``SettingsLock`` covers it,
        its master switch is readable and off, and it is not a saved setting keeping that
        switch from being ready, which stays so it can be cleared). The Enable button and
        the notes still draw. ``lock_text`` is unchanged: the write handlers keep refusing
        through it (``fail_closed=True``). False for a bot that did not opt in."""
        return await setting_hidden(setting, self.guild)

    async def pending_texts(self, feature_key: str) -> list[str]:
        """What the switched-on feature still waits for (its manifest ``Pending`` notes),
        empty when nothing or when the bot did not opt in."""
        return await feature_pending_texts(feature_key, self.guild)

    async def readiness_notices(self, path: str, *, is_on: bool,
                                feature_key: Optional[str] = None,
                                ) -> tuple[bool, list[tuple[str, Optional[str]]]]:
        """``(enable_disabled, blocks)`` for a screen that draws its own Enable button and
        notes (round E1, 2026-12-22), as a menu page draws them (``readiness_note``):

        - while the switch at ``path`` is OFF and the bot cannot honour it
          (``ready_block``), the Enable button is greyed out (True) and a "Missing
          permissions" block carries the reason and its Grant permissions link;
        - the ``Pending`` notes of ``feature_key`` (only while it is on), each a "Still to
          set up" block.

        ``(False, [])`` for a bot that did not opt in with ``PERMISSION_READINESS``. Draw
        the blocks with ``views.base.notice_blocks``. The press itself is still refused as
        before (``verdict_for`` / ``refuse``).

        Round F2 (2026-12-23, a manifest declaring ``saved_never_blocks``): while the
        switch is ON, what ``feature_key`` lacks as stored comes first, a "Missing
        permissions" block with its Grant link and a "Permission warnings" block, because
        Enable no longer waited for a saved setting. Nothing more for any other bot."""
        blocks: list[tuple[str, Optional[str]]] = []
        disabled = False
        if not is_on:
            ready = await self.ready_block(path)
            if ready is not None:
                disabled = True
                blocks.append((f"**{FEATURE_INCIDENT_TITLE}**\n\n{ready[0]}", ready[1]))
        elif feature_key and saved_never_blocks():
            verdict = await self.verdict_for(feature_key)
            if verdict is not None and not verdict.ok:
                url = self.grant_link_for(verdict)
                text = with_grant_sentence(verdict.text()) if url else verdict.text()
                blocks.append((f"**{FEATURE_INCIDENT_TITLE}**\n\n{text}", url))
            if verdict is not None and verdict.warnings:
                warnings_only = type(verdict)(problems=verdict.warnings)
                url = self.grant_link_for(warnings_only)
                text = with_grant_sentence(warnings_only.text()) if url else warnings_only.text()
                blocks.append((f"**{FEATURE_WARNINGS_TITLE}**\n\n{text}", url))
        if feature_key:
            blocks += [(f"**{PENDING_TITLE}**\n\n{text}", None)
                       for text in dict.fromkeys(await self.pending_texts(feature_key))]
        return disabled, blocks

    # -- write gating & bookkeeping -----------------------------------------

    def _allowed(self, interaction: discord.Interaction) -> bool:
        """Whether this admin may write again yet (autosave cooldown)."""
        return self.cog._check_cooldown(interaction.user.id, self.node_key, self.guild.id)

    async def _still_admin(self, interaction: discord.Interaction) -> bool:
        """Whether the member behind ``interaction`` still has panel access.

        A press on a flow screen is already checked by the panel session (every screen
        is drawn through ``_render``). A form submit is not, so a submit handler that
        writes calls this first: False means the member was answered and their panel
        closed, and nothing may be written."""
        return await ensure_panel_access(
            interaction, session=self.ctx.session, where=f"{self.node_key} form",
        )

    async def _too_fast(self, interaction: discord.Interaction) -> None:
        await self._notice(
            interaction, "Slow Down", "Please wait a moment before trying again.",
        )

    async def _after_write(
        self, interaction: discord.Interaction, action: str, old_value, new_value,
        *, key: Optional[str] = None,
    ) -> None:
        """Post-write bookkeeping: caches, audit trail, message-1 summary.

        ``key`` (round J4, 2026-12-25) names what the write changed in the change history
        when it is not this flow's own node: a screen that also holds its feature's switch
        passes the feature's key for a press of that switch. Without it the entry is stored
        under the node's key, as before."""
        self.cog._invalidate_guild_caches(self.guild.id)
        stored_as = {} if key is None else {"key": key}
        await self.cog._audit(
            interaction, self.guild.id, self.node,
            old_value=old_value, new_value=new_value,
            action=action, section=self.audit_section or None, **stored_as,
        )
        if self.ctx.refresh_parent:
            await self.ctx.refresh_parent()

    # -- navigation ---------------------------------------------------------

    async def _back_to_parent(self, interaction: discord.Interaction) -> None:
        """Return to the group menu this node was opened from."""
        if self.ctx.parent_node is not None:
            await self.cog._navigate_to(
                interaction, self.ctx.parent_node, self.guild,
                parent_node=self.ctx.grandparent_node, edit=True,
                refresh_parent=self.ctx.refresh_parent, session=self.ctx.session,
            )
        else:
            await interaction.response.edit_message(
                view=AdminLayoutBuilder().add_text("Closed.").build()
            )
