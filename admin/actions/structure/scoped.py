# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""Scoped reset/delete action factories (data wipe + bot-specific sub-actions).

These generalize the bots' bespoke reset/delete handlers. The reusable part - wiping a
list of collections scoped by ids - is done by ``mutate_scoped``. The bot-specific part is
supplied as **sub-actions**: async ``before`` / ``after`` hooks the bot passes in. Keep a
note of known sub-actions right above the action that uses them, e.g.:

    # Sub-actions (bot-supplied hooks):
    #   ecom "Reset User Stats":  after = strip level/active/prestige roles
    #                             (role_manager.remove_all_bot_roles, color+achievement kept)
    #   ecom "Delete User Data":  after = strip ALL bot roles (color + achievement included)
    #                             typed_confirm = the member's username
    #   ecom "Delete Guild Data": typed_confirm = str(guild.id)

``before``/``after`` run inside the same deferred interaction; if ``after`` returns a dict it
is merged into the result passed to ``success_text`` (so it may also carry ``message``, the
success notice body when no ``success_text`` is given, and ``audit``, see ``audit_action``).
``typed_confirm`` gates the action behind a typed-match modal (generalizes Ecom's
verify_*_deletion_confirmation).

One path (2026-12-24, owner ruling: a system built to replace another is retired). Every call
of both factories runs the checked path described here; it was opt-in from 2026-12-22 (first
used by TheCodex's "Delete Server Data"). The older plain path it replaced is gone: on a
top-level entry it answered twice after its defer, its confirm screens were not bound to the
panel session, and its failures were not logged.

Optional arguments:

- ``runner=`` (``scoped_guild_action`` only): an async callable the bot supplies IN PLACE OF
  ``specs`` when its data cannot be written as flat collection specs (nested unsets,
  compound-id filters, id joins). Give exactly one of ``specs`` / ``runner``; ``before`` /
  ``after`` hook a ``specs`` wipe only. Signature ``await runner(guild, interaction) ->
  dict``, where ``interaction`` is the one that confirmed (already deferred, so the runner
  must not answer it). The result dict:

      ok       True when the work went through. Anything else (False, missing, a result
               that is not a dict) is a failure: logged, the failure notice shown, audited
               as not completed, no success claimed.
      message  optional text: the success notice body (unless ``success_text`` is given),
               or on failure the failure notice body.
      audit    optional value recorded as the audit entry's new value; without it the
               entry records the rest of the dict (every key but ``ok`` and ``message``).
               Also read on a failure (2026-12-24), for example the counts of a partial
               delete; without it a failure records ``INCOMPLETE_AUDIT_VALUE``.
      refused  exactly True (2026-12-24) when the runner decided not to start and changed
               nothing; it wins whatever ``ok`` holds. Logged at info level, answered with
               one private plain notice (``message``, or a default line), and nothing else:
               no audit entry, no cache invalidation, no redraw. Any other value is ignored.
               Read from a runner's result only, never from an ``after`` hook's dict.

  A runner that raises is a failure too, logged with its traceback.
- ``pre_check=``: handed to the ``PanelNode`` (so the engine checks it when the entry is
  picked) and checked again on every press that can lead to the work: the confirming press,
  the Confirm button that opens the typed form, the member pick of ``scoped_member_action``,
  and the typed form's own submit, which the engine's form also re-checks for panel access
  (``PanelInputModal.on_submit``). A refusal answers privately and runs nothing.
- ``audit_action=``: after the work went through, ``cog._audit`` records one entry with this
  action (for example ``"delete"``), through the panel's normal audit path. Its new value is
  the result's ``audit`` when present, else the rest of the result (every key but ``ok`` and
  ``message``). A ``specs`` wipe's result is ``mutate_scoped``'s counts plus whatever
  ``after`` returned, so the member variant records which member only when ``after``
  returns it (the engine does not decide what an audit entry keeps about a member). A run
  that raised or reported a failure is recorded too, with the same action, because it may
  have changed part of the data before it stopped: the new value is a reported failure's
  own ``audit`` when the result holds one (2026-12-24), else ``INCOMPLETE_AUDIT_VALUE``
  (always for a run that raised). A refusal (by ``pre_check`` or by the runner's
  ``refused``), a wrong typed text and "Not Configured" ran nothing and record nothing.

Every call also runs the panel's per-member cooldown before the work, binds each screen it
draws (the confirm screen, the member picker) to the panel session, invalidates the bot's
per-server caches (``cog._invalidate_guild_caches``) after every attempt, failed ones too
since a run that stopped part way may have changed some data (not after a runner's
``refused``, which ran nothing), logs every failure, redraws
through the deferred interaction (a top-level entry with no parent page closes in place),
then sends the result as a private followup. A ``ValueError`` from ``mutate_scoped`` (a
missing required scope, no specs or an unknown mode, checked before anything is written)
answers "Not
Configured"; any other failure, a ``before`` / ``after`` hook's included, is the failure
notice.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional, Sequence, Union

import discord

from ...auth import ensure_panel_access
from ...views.panel_engine import PanelNode, ActionContext, PanelInputModal, build_confirm_view
from ...views.base import (
    AdminLayoutBuilder, readonly_container, editable_container, notice_container,
    build_notice_layout, build_failure_notice_layout, cid,
)
from ..collections.scoped import mutate_scoped

logger = logging.getLogger("AdminActions.scoped")


async def _back_to_parent(cog, ci, guild, ctx: ActionContext, *, fallback="Closed."):
    """Back / Cancel: answer a press that is not answered yet by redrawing the parent page
    (or closing in place). After a run's defer, ``_redraw_after_run`` is used instead."""
    if ctx.parent_node is not None:
        await cog._navigate_to(
            ci, ctx.parent_node, guild, parent_node=ctx.grandparent_node,
            edit=True, refresh_parent=ctx.refresh_parent, session=ctx.session,
        )
    else:
        await ci.response.edit_message(view=AdminLayoutBuilder().add_text(fallback).build())


def _typed_modal(label, expected, on_pass, gate):
    """A PanelInputModal that only calls ``on_pass`` when the typed text matches ``expected``.

    ``gate``: ``async (interaction) -> bool`` run on the submit first; False means it has
    answered with a refusal and nothing else runs."""
    async def _submit(mi: discord.Interaction, raw: str):
        if gate is not None and not await gate(mi):
            return
        if raw.strip() != str(expected):
            await mi.response.send_message(
                view=build_notice_layout("Does Not Match", "Confirmation text did not match. Cancelled."),
                ephemeral=True,
            )
            return
        await on_pass(mi)

    return PanelInputModal(
        title=f"Confirm {label}"[:45],
        label="Type to confirm",
        placeholder=str(expected),
        min_length=0,
        max_length=200,
        default="",
        on_submit_callback=_submit,
    )


# ── The one path (see the module docstring) ──

# What the run's work returns when it has already answered the admin itself
# (the specs wipe's "Not Configured"). A sentinel, not None: a runner that returns None
# has given no verdict and must be reported as a failure.
_ANSWERED = object()

# The audit entry's new value for a run that raised, or reported a failure without its own
# ``audit`` value: it may have changed or deleted part of the data before it stopped.
INCOMPLETE_AUDIT_VALUE = "did not complete: some data may have been changed or deleted"


async def _redraw_after_run(cog, ci, guild, ctx: ActionContext, *, fallback="Closed."):
    """``_back_to_parent`` for an interaction the run has already deferred: the parent page
    is redrawn through ``edit_original_response`` (``_navigate_to`` with ``edit=True`` on an
    answered interaction), and a top-level entry with no parent page closes in place."""
    if ctx.parent_node is not None:
        await cog._navigate_to(
            ci, ctx.parent_node, guild, parent_node=ctx.grandparent_node,
            edit=True, refresh_parent=ctx.refresh_parent, session=ctx.session,
        )
    else:
        await cog._send_or_edit(ci, AdminLayoutBuilder().add_text(fallback).build(), True)


def _make_checked_runner(cog, guild, ctx, node_ref, *, key, label, specs, runner, scope,
                         require, before, after, success_text, audit_action, member=None):
    """The ``run(interaction)`` of both factories: cooldown, defer, the work (``runner`` or
    the ``specs`` wipe), then on success caches, audit, redraw and the private result notice.

    ``member`` (``scoped_member_action``): the picked member, handed to ``before(guild,
    member)``, ``after(guild, member, result)`` and ``success_text(result, member)``."""
    failure_body = f"Could not complete **{label}**."

    async def _fail(ci, body):
        await ci.followup.send(view=build_failure_notice_layout("Failed", body), ephemeral=True)

    def _invalidate():
        # After every attempt, not only a success: a run that failed part way may still
        # have changed some of the data.
        try:
            cog._invalidate_guild_caches(guild.id)
        except Exception:
            logger.exception("cache invalidation after %s failed in guild %s", label, guild.id)

    async def _audit_incomplete(ci, value=INCOMPLETE_AUDIT_VALUE):
        # A run that failed may still have changed or deleted some of the data, so the
        # attempt is on the audit trail too, marked as not completed unless the runner
        # gave its own value.
        if audit_action is None:
            return
        await cog._audit(
            ci, guild.id, node_ref[0], old_value=None, new_value=value,
            action=audit_action, parent_node=ctx.parent_node,
        )

    async def _work(ci):
        """The run's work. Returns the result (the runner's, as it gave it), or
        ``_ANSWERED`` when the specs wipe has already answered ("Not Configured")."""
        if runner is not None:
            return await runner(guild, ci)
        if before is not None:
            await (before(guild, member) if member is not None else before(guild))
        try:
            result = await mutate_scoped(specs, scope, require=require)
        except ValueError:
            logger.warning("%s is missing required settings in guild %s", label, guild.id)
            await ci.followup.send(
                view=build_notice_layout("Not Configured", f"**{label}** is missing required settings."),
                ephemeral=True,
            )
            return _ANSWERED
        if after is not None:
            extra = await (
                after(guild, member, result) if member is not None else after(guild, result)
            )
            if isinstance(extra, dict):
                result = {**result, **extra}
        return {"ok": True, **result}

    async def _run(ci: discord.Interaction):
        if not cog._check_cooldown(ci.user.id, key, guild.id):
            await ci.response.send_message(
                view=build_notice_layout("Slow Down", "Please wait a moment before trying again."),
                ephemeral=True,
            )
            return
        await ci.response.defer(ephemeral=True)

        try:
            result = await _work(ci)
        except Exception:
            logger.exception(
                "%s failed in guild %s (run by user %s)", label, guild.id, ci.user.id,
            )
            _invalidate()
            await _audit_incomplete(ci)
            await _fail(ci, failure_body)
            return
        if result is _ANSWERED:
            return
        # Only a runner can refuse: a specs wipe has already run by the time ``after`` answers.
        if runner is not None and isinstance(result, dict) and result.get("refused") is True:
            logger.info(
                "%s refused by its runner in guild %s (run by user %s)",
                label, guild.id, ci.user.id,
            )
            await ci.followup.send(
                view=build_notice_layout(label, result.get("message") or f"**{label}** was not run."),
                ephemeral=True,
            )
            return
        _invalidate()

        if not isinstance(result, dict) or result.get("ok") is not True:
            logger.error(
                "%s did not complete in guild %s (run by user %s): %r",
                label, guild.id, ci.user.id, result,
            )
            if isinstance(result, dict) and "audit" in result:
                await _audit_incomplete(ci, result["audit"])
            else:
                await _audit_incomplete(ci)
            body = result.get("message") if isinstance(result, dict) else None
            await _fail(ci, body or failure_body)
            return

        if audit_action is not None:
            if "audit" in result:
                audit_value = result["audit"]
            else:
                audit_value = {k: v for k, v in result.items() if k not in ("ok", "message")}
            await cog._audit(
                ci, guild.id, node_ref[0], old_value=None, new_value=audit_value,
                action=audit_action, parent_node=ctx.parent_node,
            )
        # The work went through; a failed redraw must not hide that from the admin.
        try:
            await _redraw_after_run(cog, ci, guild, ctx)
            if ctx.refresh_parent:
                await ctx.refresh_parent()
        except Exception:
            logger.exception("redraw after %s failed in guild %s", label, guild.id)
        if success_text is not None:
            msg = success_text(result, member) if member is not None else success_text(result)
        elif result.get("message"):
            msg = result["message"]
        elif runner is None:
            msg = f"Affected {result.get('documents_affected', 0)} document(s)."
        else:
            msg = "Done."
        await ci.followup.send(view=build_notice_layout(label, msg), ephemeral=True)

    return _run


def _checked_gates(ctx: ActionContext, guild, label, pre_check):
    """``(gate, allowed)`` for one drawn entry.

    ``gate(ci)`` runs ``pre_check`` (when given) and answers its refusal privately;
    ``allowed(ci, where)`` also checks panel access when there is no panel session (with a
    session the press already passed the session's check: author lock and panel access).
    Both return False once they have answered with a refusal."""
    async def _gate(ci) -> bool:
        if pre_check is None:
            return True
        denied = await pre_check(ci, guild.id)
        if denied is None:
            return True
        logger.info(
            "%s refused for user %s in guild %s by its pre_check",
            label, getattr(getattr(ci, "user", None), "id", None), guild.id,
        )
        if ci.response.is_done():
            await ci.followup.send(view=denied, ephemeral=True)
        else:
            await ci.response.send_message(view=denied, ephemeral=True)
        return False

    async def _allowed(ci, where) -> bool:
        if ctx.session is None and not await ensure_panel_access(ci, where=where):
            return False
        return await _gate(ci)

    return _gate, _allowed


def _checked_on_run(node_ref, *, key, label, specs, runner, confirm_text, typed_confirm,
                    before, after, require, success_text, pre_check, audit_action):
    """``on_run`` for ``scoped_guild_action``: the confirm screen (typed or plain), bound to
    the panel session, with ``pre_check`` re-run on every press that can lead to the work."""
    async def _on_run(cog, interaction, guild, ctx: ActionContext):
        _gate, _allowed = _checked_gates(ctx, guild, label, pre_check)

        scope = {"guild_id": guild.id}
        run = _make_checked_runner(
            cog, guild, ctx, node_ref, key=key, label=label, specs=specs, runner=runner,
            scope=scope, require=require, before=before, after=after,
            success_text=success_text, audit_action=audit_action,
        )

        if typed_confirm is not None:
            expected = typed_confirm(guild)
            builder = AdminLayoutBuilder()
            builder.add_header(f"## {label}?")
            builder.add_item(notice_container(discord.ui.TextDisplay(
                (confirm_text or f"This will run **{label}**.")
                + f"\n\nType `{expected}` to confirm."
            )))
            btn = discord.ui.Button(label="Confirm…", style=discord.ButtonStyle.danger,
                                    custom_id=cid("scoped", "typed", key))

            async def _open(bi):
                if not await _allowed(bi, f"open {key} form"):
                    return
                await bi.response.send_modal(_typed_modal(label, expected, run, gate=_gate))

            btn.callback = _open
            row = discord.ui.ActionRow(); row.add_item(btn)
            builder.add_item(editable_container(row))

            async def _back(ci):
                await _back_to_parent(cog, ci, guild, ctx)
            back_btn = discord.ui.Button(label=ctx.back_label or "Back",
                                         style=discord.ButtonStyle.secondary,
                                         custom_id=cid("scoped", "back", key))
            back_btn.callback = _back
            brow = discord.ui.ActionRow(); brow.add_item(back_btn)
            builder.add_item(brow)
            layout = builder.build()
        else:
            async def _confirm(ci):
                if not await _allowed(ci, f"confirm {key}"):
                    return
                await run(ci)

            async def _cancel(ci):
                await _back_to_parent(cog, ci, guild, ctx, fallback="Cancelled.")
            layout = build_confirm_view(
                f"{label}?", confirm_text or f"Run **{label}**?", _confirm, _cancel,
                confirm_label=label, key=key,
            )
        await cog._send_or_edit(interaction, cog._rebind_session_view(ctx.session, layout), ctx.edit)

    return _on_run


def scoped_guild_action(
    key, *, label, specs: Optional[Sequence[dict]] = None,
    confirm_text: Optional[str] = None,
    typed_confirm: Optional[Callable] = None,
    before: Optional[Callable] = None,
    after: Optional[Callable] = None,
    require=("guild_id",),
    description="", success_text: Optional[Callable] = None,
    premium_label=None,
    runner: Optional[Callable[[discord.Guild, discord.Interaction], Awaitable[dict]]] = None,
    pre_check: Optional[Callable] = None,
    audit_action: Optional[str] = None,
) -> PanelNode:
    """Guild-scoped reset/delete: optional confirm/typed-confirm, then mutate ``specs`` over
    ``{"guild_id": gid}`` with ``before``/``after`` sub-action hooks.

    See module docstring for the sub-action convention.
    ``typed_confirm(guild) -> str`` enables a typed-match gate; ``success_text(result) -> str``.

    ``runner`` / ``pre_check`` / ``audit_action`` are optional, see the module docstring.
    Exactly one of ``specs`` / ``runner`` must be given.
    """
    if (specs is None) == (runner is None):
        raise ValueError(f"scoped_guild_action {key!r}: give exactly one of specs= or runner=")
    if runner is not None and (before is not None or after is not None):
        raise ValueError(
            f"scoped_guild_action {key!r}: before=/after= hook a specs= wipe; a runner= does its own work"
        )
    node_ref: list = [None]
    node = PanelNode(
        key=key, label=label, kind="action", description=description,
        on_run=_checked_on_run(
            node_ref, key=key, label=label, specs=specs, runner=runner,
            confirm_text=confirm_text, typed_confirm=typed_confirm,
            before=before, after=after, require=require, success_text=success_text,
            pre_check=pre_check, audit_action=audit_action,
        ),
        premium_label=premium_label, pre_check=pre_check,
    )
    node_ref[0] = node
    return node


def scoped_member_action(
    key, *, label, specs: Sequence[dict],
    confirm_text: Optional[Union[str, Callable]] = None,
    typed_confirm: Optional[Callable] = None,
    before: Optional[Callable] = None,
    after: Optional[Callable] = None,
    require=("guild_id", "user_id"),
    description="", placeholder="Select a member...",
    success_text: Optional[Callable] = None,
    premium_label=None,
    pre_check: Optional[Callable] = None,
    audit_action: Optional[str] = None,
) -> PanelNode:
    """Member-scoped reset/delete: pick a member, optional confirm/typed-confirm, then mutate
    ``specs`` over ``{"guild_id", "user_id"}`` with ``before``/``after`` sub-action hooks.

    ``confirm_text`` may be ``str`` or ``(member) -> str``; ``typed_confirm(guild, member) ->
    str`` enables a typed-match gate; ``success_text(result, member) -> str``. Without either
    confirm the pick itself runs the work.

    ``pre_check`` / ``audit_action`` are optional, see the module docstring; ``pre_check`` is
    also run on the member pick.
    """
    node_ref: list = [None]

    async def _on_run(cog, interaction, guild, ctx: ActionContext):
        _gate, _allowed = _checked_gates(ctx, guild, label, pre_check)

        builder = AdminLayoutBuilder()
        builder.add_header(f"## {label}")
        builder.add_item(readonly_container(
            discord.ui.TextDisplay(description or f"Select a member for **{label}**.")
        ))

        select = discord.ui.UserSelect(
            placeholder=placeholder, min_values=1, max_values=1,
            custom_id=cid("scoped", "member", key),
        )

        async def _picked(si: discord.Interaction):
            if not await _allowed(si, f"pick member for {key}"):
                return
            member = select.values[0]
            scope = {"guild_id": guild.id, "user_id": member.id}
            run = _make_checked_runner(
                cog, guild, ctx, node_ref, key=key, label=label, specs=specs, runner=None,
                scope=scope, require=require, before=before, after=after,
                success_text=success_text, audit_action=audit_action, member=member,
            )
            if typed_confirm is not None:
                expected = typed_confirm(guild, member)
                await si.response.send_modal(_typed_modal(label, expected, run, gate=_gate))
            elif confirm_text is not None:
                ctext = confirm_text(member) if callable(confirm_text) else confirm_text

                async def _confirm(ci):
                    if not await _allowed(ci, f"confirm {key}"):
                        return
                    await run(ci)

                async def _cancel(ci):
                    await _back_to_parent(cog, ci, guild, ctx, fallback="Cancelled.")
                layout = build_confirm_view(
                    f"{label}?", ctext, _confirm, _cancel, confirm_label=label, key=key,
                )
                await cog._send_or_edit(si, cog._rebind_session_view(ctx.session, layout), True)
            else:
                await run(si)

        select.callback = _picked
        srow = discord.ui.ActionRow(); srow.add_item(select)
        builder.add_item(editable_container(srow))

        async def _back(ci):
            await _back_to_parent(cog, ci, guild, ctx)
        back_btn = discord.ui.Button(label=ctx.back_label or "Back",
                                     style=discord.ButtonStyle.secondary,
                                     custom_id=cid("scoped", "back", key))
        back_btn.callback = _back
        brow = discord.ui.ActionRow(); brow.add_item(back_btn)
        builder.add_item(brow)

        await cog._send_or_edit(
            interaction, cog._rebind_session_view(ctx.session, builder.build()), ctx.edit,
        )

    node = PanelNode(
        key=key, label=label, kind="action", description=description,
        on_run=_on_run, premium_label=premium_label, pre_check=pre_check,
    )
    node_ref[0] = node
    return node
