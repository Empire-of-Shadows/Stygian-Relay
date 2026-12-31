"""Forwarding-rule management for the Stygian-Relay admin panel (bot-owned seam).

This lives in ``admin/settings/`` (relay's hand-written admin seam, NOT the vendored
engine). It turns the previously read-only **Forwarding Rules** section into a working
create/manage surface built entirely from the engine's generic node kinds:

* ``make_add_rule_node()``    -> an ``action`` node driving a step wizard (source channel
  -> destination server -> destination channel -> name) that calls
  ``guild_manager.add_rule``. Same-server picks use Discord's native, searchable
  ``ChannelSelect`` (no 25-channel cap); a cross-server destination is chosen by picking
  the server, then a paginated channel list (native selects can't reach another guild).
* ``make_manage_rules_node()`` -> a ``paginated_list`` node listing every rule with a
  per-item **Delete**.

Rules are persisted in exactly the shape the runtime (``commands/forward/forward.py``)
reads: a nested ``settings`` dict (``message_types``/``filters``/``formatting``/
``advanced_options``). We reuse ``RuleSetupHelper.create_initial_rule`` so a
panel-created rule carries the complete default settings - an empty
``settings`` would silently forward nothing.
"""

from __future__ import annotations

import logging
import uuid

import discord

from storage.bot_specific.relay import audit_log, guild_manager
from storage.bot_specific.relay.guild.guild_manager import rules_beyond_cap
from storage.permissions import display, evaluate_action
from storage.permissions.discord_facts import FORBIDDEN_TEXT
from storage.settings.incidents import close_rule_incidents, get_incidents
from storage.settings.permissions import (
    FORWARDING_DESTINATION,
    FORWARDING_SOURCE,
    MANIFEST,
    RULE_DESTINATION,
    RULE_SOURCE,
)
from utils.assets import (
    ART_ACTIVE,
    ART_ERROR,
    ART_LIMIT,
    interaction_can_attach,
    send_with_art,
)

from ..permission_checks import (
    cog_client_id,
    guild_facts,
    verdict_grant_link,
    with_grant_sentence,
)
from ..views.base import (
    AdminLayoutBuilder,
    build_failure_notice_layout,
    build_notice_layout,
    cid,
    editable_container,
    readonly_container,
)
from ..views.panel_engine import PanelInputModal, PanelNode

logger = logging.getLogger("RelayForwardingActions")

# Channel kinds a rule can forward between. Announcement (news) channels are
# TextChannel instances, so they forward the same way; include both so the
# native picker and the cross-guild list surface them.
_TEXTLIKE_TYPES = [discord.ChannelType.text, discord.ChannelType.news]

# Cross-guild channel list page size. StringSelect is hard-capped at 25 options
# and, unlike the native ChannelSelect, can't be populated by Discord, so we
# paginate a foreign guild's channels ourselves.
_CROSS_CHANNEL_PAGE = 25

# Cooldown key for the create action (shared per user via cog._check_cooldown).
_ADD_RULE_KEY = "relay_add_rule"

# What a rule loses without them, said after the names the manifest check found.
_SOURCE_WHY = (
    "A rule needs them to see new messages. Without Read Message History, messages with "
    "links could lose their preview."
)
_DESTINATION_WHY = (
    "A rule needs them to post copies whole. Without them, copies would be refused or lose "
    "their attachments, link previews or later parts."
)


class _Refusal(str):
    """A refusal text with the Grant permissions link for what the bot lacks in the whole
    server, or None when a channel's own settings are to blame."""

    grant_url: str | None = None


def _pick_verdict(feature, guild: discord.Guild, channel):
    """What the bot lacks to use ``channel`` as this side of a rule, judged in the server the
    channel is in. The needs are the manifest's (``storage/settings/permissions.py``)."""
    return evaluate_action(MANIFEST, feature.key, guild_facts(guild), channel_id=channel.id)


def _permission_refusal(cog, verdict, guild: discord.Guild, why: str) -> _Refusal:
    body = f"{verdict.text()}\n\n{why}"
    url = verdict_grant_link(verdict, guild, cog_client_id(cog), facts=guild_facts(guild))
    refusal = _Refusal(with_grant_sentence(body) if url else body)
    refusal.grant_url = url
    return refusal


def _needs_text(feature) -> str:
    """The names of everything a picked channel needs, as a sentence part: A, B and C."""
    names = [display(name, "channel") for name in feature.channels[0].perms]
    return ", ".join(names[:-1]) + " and " + names[-1]


async def _send_art_notice(send, interaction: discord.Interaction, title: str, body: str, art: str) -> None:
    """The ephemeral ``build_notice_layout(title, body)`` notice with a relay crest beside its
    text, and a Grant permissions button when ``body`` is a refusal that carries one. Every
    notice is a new message, never edited later, so the picture is uploaded once.
    Without Attach Files here (or if Discord refuses the picture) the notice is sent exactly
    as it was without art."""
    link = getattr(body, "grant_url", None)
    await send_with_art(
        send, art,
        lambda: {"view": build_notice_layout(title, body, link_url=link), "ephemeral": True},
        can_attach=interaction_can_attach(interaction),
        guild_id=getattr(interaction, "guild_id", None),
    )


# ─── Premium: rules switched on beyond the cap that applies ──────────────────

def _rules_word(n: int) -> str:
    return f"{n} active rule" + ("" if n == 1 else "s")


def premium_cap_notes(rules: list, limits: dict) -> tuple[str | None, dict[int, tuple[str, str]]]:
    """What the panel says about rules switched on beyond the cap premium allows right now.

    Nothing is ever switched off for premium: a rule stays exactly as the admin left it,
    and only the forwarding of the rules beyond the cap stops (``forward.py`` counts the
    oldest rules first, ``rules_within_cap``). This returns the section summary (None when
    there is nothing to say) and, per rule (keyed by ``id(rule)``), a short tag for the
    option label (plain text) and a suffix for its list line (markdown). The text goes
    away by itself when premium returns or enough rules are deleted or paused.

    - Rules beyond the cap that applies right now (``run_max_rules``) are marked as switched
      on but not forwarding: over the premium limit while premium or its grace lasts, or
      "premium expired" after the grace.
    - In the grace period, the rules that still forward but are beyond the FREE cap are
      marked with the date they stop.
    - A server with no run-time cap (it never had premium) gets no notes: every rule it has
      switched on forwards. The dashboard says the same (premium_rule_notices).
    """
    run_cap = limits["run_max_rules"]
    if run_cap is None:
        return None, {}
    run_cap = int(run_cap)
    free_cap = int(limits["free_max_rules"])
    not_running = rules_beyond_cap(rules, run_cap)
    held_back = {id(r) for r in not_running}
    stopping = (
        [r for r in rules_beyond_cap(rules, free_cap) if id(r) not in held_back]
        if limits.get("in_grace") else []
    )
    if not not_running and not stopping:
        return None, {}

    notes: dict[int, tuple[str, str]] = {}
    sentences: list[str] = []
    if stopping:
        ends = limits.get("grace_ends_at")
        until = f"until <t:{int(ends)}:f>" if ends else "for 3 days after premium ended"
        stops = f"stops forwarding <t:{int(ends)}:R>" if ends else "stops when the grace period ends"
        sentences.append(
            f"{_rules_word(len(stopping))} beyond the free limit of {free_cap} keep forwarding "
            f"{until}, then stop until premium is renewed."
        )
        notes.update({id(r): ("[premium ending] ", f" - {stops}") for r in stopping})
    if not_running:
        if limits.get("premium_expired"):
            sentences.append(
                f"{_rules_word(len(not_running))} beyond the free limit of {run_cap} are "
                "switched on but not forwarding."
            )
            suffix = " - not forwarding: premium expired"
        else:
            sentences.append(
                f"{_rules_word(len(not_running))} beyond the premium limit of {run_cap} are "
                "switched on but not forwarding."
            )
            suffix = " - not forwarding: over the premium limit"
        notes.update({id(r): ("[not forwarding] ", suffix) for r in not_running})

    if limits.get("in_grace"):
        head = "**Premium has ended.**"
    elif limits.get("premium_expired"):
        head = "**Premium has expired.**"
    else:
        head = "**Over the premium limit.**"
    tail = "They are marked below. Nothing is deleted or changed."
    if not_running:
        tail += (
            " Delete some here or pause them on the dashboard"
            + (", or renew premium," if limits.get("premium_expired") else ",")
            + " and the rest forward again."
        )
    return " ".join([head, *sentences, tail]), notes


# ─── Rules a missing permission stopped ──────────────────────────────────────

# Per failing side: what the rule cannot do, and what Discord refused when it gave no reason.
# Kept short: ten rules with the longest names, failing on both sides, must fit the list page
# (test_permission_panel_2026_12_29.py measures it).
_FAILED_SIDE = {
    FORWARDING_SOURCE.key: ("no link previews", "no link previews: Discord refused"),
    FORWARDING_DESTINATION.key: ("cannot post", "Discord refused the last copy"),
}


async def rule_failure_notes(guild_id, rules: list) -> dict[str, str]:
    """What stopped each of these rules the last time it ran (rule id -> list line suffix),
    from the open permission failures. Only rules that still exist, and only this server's own
    rules: a rule of another server that posts here is not this server's to see. Empty when
    the failures cannot be read, so the list always opens."""
    try:
        docs = await get_incidents().open_for(guild_id)
    except Exception:
        logger.warning("Could not read the permission failures of guild %s", guild_id, exc_info=True)
        return {}
    known = {str(rule.get("rule_id")) for rule in rules}
    notes: dict[str, str] = {}
    for doc in docs:
        rule_id = str(doc.get("target") or "")
        words = _FAILED_SIDE.get(str(doc.get("feature")))
        if words is None or rule_id not in known:
            continue
        names = ", ".join(display(name, "channel") for name in doc.get("missing") or ())
        # An unexplained refusal lists every permission it might be, so none is named here.
        explained = names and FORBIDDEN_TEXT not in str(doc.get("text") or "")
        note = f"{words[0]}: {names} missing" if explained else words[1]
        notes[rule_id] = f"{notes.get(rule_id, '')} - {note}"
    return notes


def rule_failures_line(count: int) -> str | None:
    """The section summary for ``count`` failing rules, None when there are none."""
    if not count:
        return None
    rules, they = ("1 rule", "It is") if count == 1 else (f"{count} rules", "They are")
    return (
        f"**Missing permissions:** {rules} affected. {they} marked in the list. "
        "**Feature Toggles** explains what the bot needs, and where."
    )


# ─── Add Rule: step wizard ───────────────────────────────────────────────────

class AddRuleFlow:
    """A short-lived state machine driving the Add-Rule wizard on message 2.

    One instance per ``on_run`` invocation. State (chosen source/destination) lives
    on the instance; each step rebuilds and re-renders the message-2 LayoutView.
    """

    def __init__(self, cog, guild: discord.Guild, ctx, bot):
        self.cog = cog
        self.guild = guild
        self.ctx = ctx
        self.bot = bot

        self.source_id: int | None = None
        self.dest_guild_id: int | None = None
        self.dest_channel_id: int | None = None
        self.dest_page: int = 0
        # Whether the destination-server step was actually shown (it's skipped
        # when the only candidate is this server) - controls where Back goes.
        self.showed_server_step: bool = False
        # Appended to the pickers' custom ids and changed after a refused pick, so the
        # redrawn picker is a new component and Discord drops the refused highlight
        # (otherwise re-picking the same channel after fixing it fires nothing).
        self._picker_nonce: str = ""

    # -- rendering plumbing ---------------------------------------------------

    async def _render(self, interaction: discord.Interaction, view: discord.ui.LayoutView) -> None:
        """Edit message 2 in place, keeping the view bound to the panel session.

        Every wizard screen is drawn through here, and bound with the engine cog's own
        ``_rebind_session_view`` (2026-12-20, as TheHost's premium screens): the session's
        author lock and its per-press panel access re-check (``PanelSession.register_view``
        -> ``auth.ensure_panel_access``) cover every pick and button, and the press resets
        the session's idle timer. The one write, the name form, is the engine's
        ``PanelInputModal``, which re-checks access in its own ``on_submit``."""
        if self.ctx.session is not None:
            try:
                self.cog._rebind_session_view(self.ctx.session, view)
            except Exception:
                logger.debug("binding the add-rule step to the session failed", exc_info=True)
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=view)
            else:
                await interaction.response.edit_message(view=view)
        except discord.HTTPException as e:
            # 40060: interaction already acknowledged - fall back to editing the
            # original response instead of a second acknowledgement.
            if getattr(e, "code", None) == 40060:
                try:
                    await interaction.edit_original_response(view=view)
                except discord.HTTPException as e2:
                    logger.warning("add-rule render fallback failed: %s", e2)
            else:
                logger.warning("add-rule render failed: %s", e)

    def _picker_id(self, key: str) -> str:
        return cid("relayrule", key) + (f":{self._picker_nonce}" if self._picker_nonce else "")

    @staticmethod
    async def _notice(interaction: discord.Interaction, title: str, body: str, art: str | None = None) -> None:
        """An ephemeral notice, whether or not the interaction was already answered, with
        ``art`` as its crest when given."""
        if art is not None:
            send = (
                interaction.followup.send if interaction.response.is_done()
                else interaction.response.send_message
            )
            await _send_art_notice(send, interaction, title, body, art)
            return
        view = build_notice_layout(title, body)
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)

    async def _refuse_pick(self, interaction: discord.Interaction, title: str, body: str, rerender) -> None:
        """Say why a pick was refused, then redraw the step with fresh picker ids.

        Every refused pick is a channel the bot cannot watch or use, so the notice carries
        the error crest. The redraw edits the wizard message without ``attachments=``, so
        that message keeps exactly the attachments it had (none) and uploads nothing."""
        await interaction.response.defer()
        await _send_art_notice(interaction.followup.send, interaction, title, body, ART_ERROR)
        self._picker_nonce = uuid.uuid4().hex[:8]
        await rerender(interaction)

    @staticmethod
    def _button(label: str, style: discord.ButtonStyle, cb, key: str) -> discord.ui.Button:
        btn = discord.ui.Button(label=label, style=style, custom_id=cid("relayrule", key))
        btn.callback = cb
        return btn

    @staticmethod
    def _row(*items: discord.ui.Item) -> discord.ui.ActionRow:
        row = discord.ui.ActionRow()
        for it in items:
            row.add_item(it)
        return row

    # -- navigation -----------------------------------------------------------

    async def _back_to_panel(self, interaction: discord.Interaction) -> None:
        if self.ctx.parent_node is not None:
            await self.cog._navigate_to(
                interaction, self.ctx.parent_node, self.guild,
                parent_node=self.ctx.grandparent_node, edit=True,
                refresh_parent=self.ctx.refresh_parent, session=self.ctx.session,
            )
        else:
            await self._render(interaction, AdminLayoutBuilder().add_text("Closed.").build())

    async def _cancel(self, interaction: discord.Interaction) -> None:
        await self._back_to_panel(interaction)

    async def _back_from_channel(self, interaction: discord.Interaction) -> None:
        if self.showed_server_step:
            await self.render_destination_server(interaction)
        else:
            await self.render_source(interaction)

    # -- Step 1: source channel ----------------------------------------------

    async def render_source(self, interaction: discord.Interaction) -> None:
        b = AdminLayoutBuilder()
        b.add_header("## Add Forwarding Rule")
        b.add_item(readonly_container(discord.ui.TextDisplay(
            "**Step 1 of 3 - Source channel**\n"
            "Choose the channel to forward messages **from**. Start typing to "
            "search this server's channels."
        )))

        select = discord.ui.ChannelSelect(
            channel_types=_TEXTLIKE_TYPES,
            placeholder="Select source channel...",
            min_values=1, max_values=1,
            custom_id=self._picker_id("src"),
        )

        async def _picked(inter: discord.Interaction):
            channel_id = select.values[0].id
            err = self._validate_source(channel_id)
            if err:
                await self._refuse_pick(inter, "Cannot watch that channel", err, self.render_source)
                return
            self.source_id = channel_id
            await self.render_destination_server(inter)

        select.callback = _picked
        b.add_item(editable_container(self._row(select)))
        b.add_item(self._row(self._button(
            self.ctx.back_label or "Back", discord.ButtonStyle.secondary, self._cancel, "src_back",
        )))
        await self._render(interaction, b.build())

    # -- Step 2: destination server ------------------------------------------

    @staticmethod
    async def _shares_guild(g: discord.Guild, user_id: int) -> bool:
        """Is ``user_id`` a member of ``g``?

        Relay does not request the privileged members intent, so the member
        cache is empty for everyone but the bot itself and whoever has spoken
        recently. A cache hit is authoritative; a miss has to be settled over
        REST rather than read as "not a member", which would silently hide
        legitimate destination servers from the rule wizard.
        """
        if g.get_member(user_id) is not None:
            return True
        try:
            await g.fetch_member(user_id)
            return True
        except discord.NotFound:
            return False
        except discord.HTTPException as e:
            logger.debug("fetch_member failed for guild %s: %s", g.id, e)
            return False

    async def _candidate_guilds(self, user_id: int) -> list[discord.Guild]:
        """This server first, then every other guild the bot AND the acting admin
        share whose inbound allowlist opts this server in (so cross-server forwards
        can actually deliver, and the admin can see the target's channels)."""
        out: list[discord.Guild] = [self.guild]
        for g in self.bot.guilds:
            if g.id == self.guild.id:
                continue
            if not await self._shares_guild(g, user_id):
                continue
            try:
                if not await guild_manager.is_inbound_allowed(str(g.id), self.guild.id):
                    continue
            except Exception:
                logger.debug("is_inbound_allowed check failed for %s", g.id, exc_info=True)
                continue
            out.append(g)
        return out

    async def render_destination_server(self, interaction: discord.Interaction) -> None:
        # The candidate scan below can hit REST (fetch_member per shared guild)
        # plus Mongo, which can outlive Discord's 3-second component-ack window
        # and kill the interaction token (10062 Unknown interaction). Ack first;
        # _render then edits via edit_original_response.
        if not interaction.response.is_done():
            await interaction.response.defer()

        # The scan can genuinely run ~10 seconds and a silent panel reads as
        # frozen, so when there is anything to scan, say so on Message 3 (the
        # panel's notice lane). The notice is deleted once the step renders so
        # it never outlives the wait it describes.
        notice = None
        if any(g.id != self.guild.id for g in self.bot.guilds):
            try:
                notice = await interaction.followup.send(
                    view=build_notice_layout(
                        "Checking other servers",
                        "Looking for servers that can also receive forwards from "
                        "here - ones both you and I are in that allow inbound "
                        "forwards from this server. This can take about 10 "
                        "seconds; the panel moves on by itself.",
                    ),
                    ephemeral=True,
                )
            except discord.HTTPException:
                logger.debug("destination-scan notice failed to send", exc_info=True)

        try:
            candidates = await self._candidate_guilds(interaction.user.id)
            if len(candidates) <= 1:
                # No real choice - destination is this server. Skip straight to the
                # channel picker (a single pre-selected option wouldn't fire a callback).
                self.showed_server_step = False
                self.dest_guild_id = self.guild.id
                self.dest_page = 0
                await self.render_destination_channel(interaction)
                return

            self.showed_server_step = True
            b = AdminLayoutBuilder()
            b.add_header("## Add Forwarding Rule")
            b.add_item(readonly_container(discord.ui.TextDisplay(
                "**Step 2 of 3 - Destination server**\n"
                "Same server is the common case. You can also forward into another "
                "server that the bot and you both share and that allows inbound "
                "forwards from here."
            )))

            options = []
            for g in candidates[:25]:
                desc = "This server" if g.id == self.guild.id else f"Server ID: {g.id}"
                options.append(discord.SelectOption(
                    label=g.name[:100], value=str(g.id), description=desc[:100],
                ))
            select = discord.ui.Select(
                placeholder="Select destination server...",
                options=options, min_values=1, max_values=1,
                custom_id=cid("relayrule", "dguild"),
            )

            async def _picked(inter: discord.Interaction):
                self.dest_guild_id = int(select.values[0])
                self.dest_channel_id = None
                self.dest_page = 0
                await self.render_destination_channel(inter)

            select.callback = _picked
            b.add_item(editable_container(self._row(select)))
            b.add_item(self._row(
                self._button("Back", discord.ButtonStyle.secondary, self._back_to_source, "dguild_back"),
                self._button("Cancel", discord.ButtonStyle.secondary, self._cancel, "dguild_cancel"),
            ))
            await self._render(interaction, b.build())
        finally:
            if notice is not None:
                try:
                    await notice.delete()
                except discord.HTTPException:
                    logger.debug("destination-scan notice cleanup failed", exc_info=True)

    async def _back_to_source(self, interaction: discord.Interaction) -> None:
        await self.render_source(interaction)

    # -- Step 3: destination channel -----------------------------------------

    async def render_destination_channel(self, interaction: discord.Interaction) -> None:
        same_server = self.dest_guild_id is None or self.dest_guild_id == self.guild.id
        if same_server:
            await self._render_dest_channel_same(interaction)
        else:
            await self._render_dest_channel_cross(interaction)

    async def _render_dest_channel_same(self, interaction: discord.Interaction) -> None:
        b = AdminLayoutBuilder()
        b.add_header("## Add Forwarding Rule")
        b.add_item(readonly_container(discord.ui.TextDisplay(
            "**Step 3 of 3 - Destination channel**\n"
            "Choose the channel to forward messages **to** in this server. Start "
            "typing to search."
        )))

        select = discord.ui.ChannelSelect(
            channel_types=_TEXTLIKE_TYPES,
            placeholder="Select destination channel...",
            min_values=1, max_values=1,
            custom_id=self._picker_id("dst"),
        )

        async def _picked(inter: discord.Interaction):
            channel_id = select.values[0].id
            err = await self._validate_destination(channel_id)
            if err:
                await self._refuse_pick(
                    inter, "Cannot use that channel", err, self._render_dest_channel_same,
                )
                return
            self.dest_channel_id = channel_id
            await self.render_name(inter)

        select.callback = _picked
        b.add_item(editable_container(self._row(select)))
        b.add_item(self._row(
            self._button("Back", discord.ButtonStyle.secondary, self._back_from_channel, "dst_back"),
            self._button("Cancel", discord.ButtonStyle.secondary, self._cancel, "dst_cancel"),
        ))
        await self._render(interaction, b.build())

    async def _render_dest_channel_cross(self, interaction: discord.Interaction) -> None:
        target = self.bot.get_guild(self.dest_guild_id)
        if target is None or target.me is None:
            await self._notice(
                interaction, "Server unavailable",
                "I'm no longer in that server. Pick a different destination server.",
            )
            return

        # Filtered on the SAME set _validate_destination enforces, so the picker
        # never offers a channel that the very next step would then refuse.
        channels = [
            c for c in target.text_channels
            if _pick_verdict(RULE_DESTINATION, target, c).ok
        ]
        if not channels:
            await self._notice(
                interaction, "No writable channels",
                f"I can't forward into any channel in **{target.name}**. Grant me "
                f"{_needs_text(RULE_DESTINATION)} there, or pick another server.",
                art=ART_ERROR,
            )
            return

        total_pages = max(1, (len(channels) + _CROSS_CHANNEL_PAGE - 1) // _CROSS_CHANNEL_PAGE)
        self.dest_page = max(0, min(self.dest_page, total_pages - 1))
        start = self.dest_page * _CROSS_CHANNEL_PAGE
        page_channels = channels[start:start + _CROSS_CHANNEL_PAGE]

        b = AdminLayoutBuilder()
        b.add_header("## Add Forwarding Rule")
        b.add_item(readonly_container(discord.ui.TextDisplay(
            f"**Step 3 of 3 - Destination channel**\n"
            f"Channel in **{target.name}** to forward messages **to**.\n"
            f"Page {self.dest_page + 1} of {total_pages} "
            f"({len(channels)} channels I can forward into)."
        )))

        options = [
            discord.SelectOption(
                label=f"#{c.name}"[:100], value=str(c.id), description=f"ID: {c.id}"[:100],
            )
            for c in page_channels
        ]
        select = discord.ui.Select(
            placeholder="Select destination channel...",
            options=options, min_values=1, max_values=1,
            custom_id=self._picker_id("dstx"),
        )

        async def _picked(inter: discord.Interaction):
            channel_id = int(select.values[0])
            err = await self._validate_destination(channel_id)
            if err:
                await self._refuse_pick(
                    inter, "Cannot use that channel", err, self._render_dest_channel_cross,
                )
                return
            self.dest_channel_id = channel_id
            await self.render_name(inter)

        select.callback = _picked
        b.add_item(editable_container(self._row(select)))

        if total_pages > 1:
            async def _prev(inter: discord.Interaction):
                self.dest_page -= 1
                await self._render_dest_channel_cross(inter)

            async def _next(inter: discord.Interaction):
                self.dest_page += 1
                await self._render_dest_channel_cross(inter)

            b.add_item(self._row(
                self._button("Prev", discord.ButtonStyle.secondary, _prev, "dstx_prev"),
                self._button("Next", discord.ButtonStyle.secondary, _next, "dstx_next"),
            ))

        b.add_item(self._row(
            self._button("Back", discord.ButtonStyle.secondary, self._back_to_server, "dstx_back"),
            self._button("Cancel", discord.ButtonStyle.secondary, self._cancel, "dstx_cancel"),
        ))
        await self._render(interaction, b.build())

    async def _back_to_server(self, interaction: discord.Interaction) -> None:
        await self.render_destination_server(interaction)

    # -- Step 4: name + create -----------------------------------------------

    async def render_name(self, interaction: discord.Interaction) -> None:
        src = self.guild.get_channel(self.source_id)
        target = self.bot.get_guild(self.dest_guild_id) if self.dest_guild_id else self.guild
        target = target or self.guild
        dst = target.get_channel(self.dest_channel_id)
        cross = target.id != self.guild.id

        lines = [
            f"**Source:** {src.mention if src else f'<#{self.source_id}>'}",
            f"**Destination:** {dst.mention if dst else f'<#{self.dest_channel_id}>'}"
            + (f" in **{target.name}**" if cross else ""),
        ]
        if cross:
            lines.append(
                "-# Cross-server rule - it keeps working only while "
                f"**{target.name}** allows inbound forwards from this server and "
                "I can post there."
            )

        b = AdminLayoutBuilder()
        b.add_header("## Add Forwarding Rule")
        b.add_item(readonly_container(discord.ui.TextDisplay(
            "**Review and create**\n" + "\n".join(lines)
        )))

        async def _open_modal(inter: discord.Interaction):
            default_name = self._auto_name(src, dst, cross, target)
            modal = PanelInputModal(
                title="Name this rule",
                label="Rule name (optional)",
                placeholder=default_name[:100],
                min_length=0, max_length=100, default="",
                on_submit_callback=self._create, required=False,
            )
            await inter.response.send_modal(modal)

        b.add_item(editable_container(self._row(
            self._button("Create Rule", discord.ButtonStyle.success, _open_modal, "create"),
        )))
        b.add_item(self._row(
            self._button("Back", discord.ButtonStyle.secondary, self._back_to_channel, "name_back"),
            self._button("Cancel", discord.ButtonStyle.secondary, self._cancel, "name_cancel"),
        ))
        await self._render(interaction, b.build())

    async def _back_to_channel(self, interaction: discord.Interaction) -> None:
        await self.render_destination_channel(interaction)

    def _auto_name(self, src, dst, cross: bool, target) -> str:
        s = f"#{src.name}" if src else f"channel {self.source_id}"
        d = f"#{dst.name}" if dst else f"channel {self.dest_channel_id}"
        name = f"Forward from {s} to {d}"
        if cross and target is not None:
            name += f" in {target.name}"
        return name[:100]  # the longest name the dashboard accepts

    def _validate_source(self, channel_id: int | None) -> str | None:
        """Return an error string if the bot cannot watch ``channel_id``, else None."""
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if channel is None:
            return "That channel no longer exists or I cannot see it."
        verdict = _pick_verdict(RULE_SOURCE, self.guild, channel)
        if not verdict.ok:
            return _permission_refusal(self.cog, verdict, self.guild, _SOURCE_WHY)
        return None

    async def _validate_destination(self, channel_id: int) -> str | None:
        """Return an error string if ``channel_id`` can't be a destination, else None."""
        dest_guild_id = self.dest_guild_id or self.guild.id
        target = self.bot.get_guild(dest_guild_id)
        if target is None or target.me is None:
            return "I'm no longer in that server. Pick a different destination server."
        channel = target.get_channel(channel_id)
        if channel is None or not isinstance(channel, discord.TextChannel):
            return "That channel no longer exists or isn't a text channel."
        verdict = _pick_verdict(RULE_DESTINATION, target, channel)
        if not verdict.ok:
            return _permission_refusal(self.cog, verdict, target, _DESTINATION_WHY)
        cross = target.id != self.guild.id
        if not cross and channel_id == self.source_id:
            return "Source and destination channels must be different."
        if cross and not await guild_manager.is_inbound_allowed(str(target.id), self.guild.id):
            return (
                f"**{target.name}** doesn't allow inbound forwards from this "
                "server. Ask its admins to add this server to their inbound "
                "allowlist first."
            )
        return None

    async def _build_rule_data(self, name: str | None, dest_guild_id: int) -> dict:
        # Reuse the wizard's default-settings factory so panel-created rules are
        # identical to /forward-created ones (the runtime needs the nested
        # settings; an empty settings dict forwards nothing).
        from commands.forward.setup_helpers.rule_setup import rule_setup_helper

        base = await rule_setup_helper.create_initial_rule(
            source_channel_id=self.source_id,
            destination_channel_id=self.dest_channel_id,
            rule_name=name,
        )
        return {
            "rule_name": base.get("name"),
            "source_channel_id": base.get("source_channel_id"),
            "destination_channel_id": base.get("destination_channel_id"),
            "destination_guild_id": dest_guild_id,
            "enabled": base.get("is_active", True),
            "settings": {
                "message_types": base.get("message_types", {}),
                "filters": base.get("filters", {}),
                "formatting": base.get("formatting", {}),
                "advanced_options": base.get("advanced_options", {}),
            },
        }

    async def _create(self, interaction: discord.Interaction, raw_name: str) -> None:
        if not self.cog._check_cooldown(interaction.user.id, _ADD_RULE_KEY):
            await interaction.response.send_message(
                view=build_notice_layout("Slow down", "Please wait a moment and try again."),
                ephemeral=True,
            )
            return
        if not self.source_id or not self.dest_channel_id:
            await interaction.response.send_message(
                view=build_notice_layout("Incomplete", "Pick a source and destination channel first."),
                ephemeral=True,
            )
            return
        # Re-validate at the last moment - channels/permissions may have changed
        # while the wizard was open.
        err = await self._validate_destination(self.dest_channel_id)
        if err:
            await _send_art_notice(
                interaction.response.send_message, interaction, "Cannot use that channel", err, ART_ERROR,
            )
            return
        err = self._validate_source(self.source_id)
        if err:
            await _send_art_notice(
                interaction.response.send_message, interaction, "Cannot watch that channel", err, ART_ERROR,
            )
            return

        await interaction.response.defer(ephemeral=True)
        name = (raw_name or "").strip()
        if not name:
            # Blank submission -> use the friendly auto-name (channel names, same as the
            # modal placeholder), not the raw-ID fallback baked into create_initial_rule.
            src = self.guild.get_channel(self.source_id)
            target = self.bot.get_guild(self.dest_guild_id) if self.dest_guild_id else self.guild
            dst = target.get_channel(self.dest_channel_id) if target else None
            cross = bool(self.dest_guild_id and self.dest_guild_id != self.guild.id)
            name = self._auto_name(src, dst, cross, target)
        dest_guild_id = self.dest_guild_id or self.guild.id
        rule_data = await self._build_rule_data(name, dest_guild_id)

        try:
            ok, reason = await guild_manager.add_rule(guild_id=str(self.guild.id), **rule_data)
        except Exception:
            logger.exception("add_rule failed for guild %s", self.guild.id)
            ok, reason = False, "error"

        if ok:
            self.cog._invalidate_guild_caches(self.guild.id)
            await self._audit(interaction, rule_data)
            logger.info(
                "Admin %s created forwarding rule %s (%s -> %s) in guild %s",
                interaction.user, rule_data["rule_name"], rule_data["source_channel_id"],
                rule_data["destination_channel_id"], self.guild.id,
            )
            await self._back_to_panel(interaction)
            if self.ctx.refresh_parent:
                await self.ctx.refresh_parent()
            await _send_art_notice(
                interaction.followup.send, interaction,
                "Rule created",
                f"Now forwarding <#{rule_data['source_channel_id']}> to "
                f"<#{rule_data['destination_channel_id']}>.",
                ART_ACTIVE,
            )
            return

        if reason == "limit_reached":
            limits = await guild_manager.get_guild_limits(str(self.guild.id))
            cap = limits.get("max_rules", 3)
            await _send_art_notice(
                interaction.followup.send, interaction,
                "Rule limit reached",
                f"You've hit the active-rule limit ({cap}). Delete a rule from the "
                "**Forwarding Rules** list, or pause one on the dashboard.",
                ART_LIMIT,
            )
        else:
            # An unexpected failure (add_rule raised or reported "error"), so the notice
            # ends with the support-server line; the limit refusal above does not.
            await interaction.followup.send(
                view=build_failure_notice_layout(
                    "Could not save",
                    "Something went wrong saving the rule. Please try again.",
                ),
                ephemeral=True,
            )

    async def _audit(self, interaction: discord.Interaction, rule_data: dict) -> None:
        try:
            # category "rules", matching the dashboard's writers - the audit page's
            # "Forwarding rules" filter reads this category, and panel-made rule
            # changes used to file under "settings" and vanish from that filter
            # (fixed 2026-08-24; older entries keep their category).
            await audit_log.log(
                "rules", str(self.guild.id), str(interaction.user.id), "create_rule",
                {
                    "actor_name": str(interaction.user),
                    "rule_name": rule_data["rule_name"],
                    "source_channel_id": rule_data["source_channel_id"],
                    "destination_channel_id": rule_data["destination_channel_id"],
                    "destination_guild_id": rule_data["destination_guild_id"],
                },
            )
        except Exception:
            logger.debug("audit create_rule failed", exc_info=True)


# ─── Forwarding Rules: the list IS the section ──────────────────────────

def make_forwarding_rules_node(async_description=None) -> PanelNode:
    """The Forwarding Rules section: opens STRAIGHT into the rules list, with
    Add Rule as a button inside it (owner ruling 2026-08-24 - no submenu
    dropdown between an admin and their rules). Replaces the old menu that
    held separate Add Rule / Manage Rules entries."""

    async def _launch_wizard(cog, interaction, guild, ctx):
        # Same contract as an action node's on_run; ctx.parent_node is the
        # list itself, so the wizard's back-to-panel lands on the rules list.
        flow = AddRuleFlow(cog, guild, ctx, interaction.client)
        await flow.render_source(interaction)

    async def _items(guild_id) -> list:
        rules = await guild_manager.get_guild_rules(str(guild_id))
        # Rules switched on beyond the cap premium allows right now still show as "on",
        # with a note that they are not forwarding (or stop soon, in the grace period).
        # Copies, so the note never reaches a cached settings document.
        limits = await guild_manager.get_guild_limits(str(guild_id))
        _summary, notes = premium_cap_notes(rules, limits)
        failures = await rule_failure_notes(guild_id, rules)
        out = []
        for rule in rules:
            tag, suffix = notes.get(id(rule), ("", ""))
            failure = failures.get(str(rule.get("rule_id")), "")
            out.append({**rule, "_cap_tag": tag, "_cap_note": suffix, "_failure": failure})
        return out

    async def _count(guild_id) -> int:
        return len(await guild_manager.get_guild_rules(str(guild_id)))

    def _format_line(item: dict, _abs_index: int) -> str:
        name = item.get("rule_name") or "(unnamed)"
        src = item.get("source_channel_id")
        dst = item.get("destination_channel_id")
        status = "on" if item.get("is_active") else "off"
        return (
            f"**{name}** ({status}) - <#{src}> -> <#{dst}>"
            f"{item.get('_cap_note', '')}{item.get('_failure', '')}"
        )

    def _option_label(item: dict, _abs_index: int) -> str:
        name = item.get("rule_name") or "(unnamed)"
        marker = item.get("_cap_tag", "") if item.get("is_active") else "[off] "
        if item.get("_failure"):
            marker += "[permission] "
        return f"{marker}{name}"[:100]

    def _item_value(item: dict) -> str:
        return str(item.get("rule_id"))

    def _confirm_line(item: dict) -> str:
        name = item.get("rule_name") or "(unnamed)"
        return f"Permanently delete rule **{name}**? This can't be undone."

    def _history_value(item: dict) -> dict:
        # The dashboard's change history names the rule from this; the rule itself is gone.
        return {"rule_id": _item_value(item), "rule_name": item.get("rule_name") or None}

    async def _delete(guild_id, rule_id: str) -> bool:
        deleted = await guild_manager.permanently_delete_rule(str(guild_id), rule_id)
        if deleted:
            await close_rule_incidents(guild_id, rule_id)
        return deleted

    return PanelNode(
        key="forwarding_rules",
        label="Forwarding Rules",
        kind="paginated_list",
        description=(
            "Your forwarding rules. **Add Rule** creates one; the menu below "
            "deletes one."
        ),
        async_description=async_description,
        # Promoted to the panel root when the wrapper menu was removed
        # (2026-08-24); this keeps its audit history under the section name it
        # always had instead of splitting the dashboard's filter across two.
        audit_section="forwarding_rules",
        list_get_items=_items,
        list_count=_count,
        list_format_line=_format_line,
        list_item_option_label=_option_label,
        list_item_value=_item_value,
        list_page_size=10,
        list_action_label="Delete",
        list_action=_delete,
        list_action_confirm_line=_confirm_line,
        list_action_audit_value=_history_value,
        list_extra_action_label="Add Rule",
        list_extra_action=_launch_wizard,
    )
