# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
admin_engine - panel authorization gate (vendored engine module).

Centralizes the role-based access logic every bot shares:

- ``resolve_panel_role_from_config`` - compute a caller's tier ("admin" | "none")
  from manage_guild + the admin role-id list stored in config. A bot's
  ``bindings.resolve_panel_role`` delegates here instead of hand-rolling get_panel_role.
- ``manage_guild_pre_check`` - a reusable ``pre_check`` for the panel-access role-picker node
  so only Manage-Server members can change who has panel access.
- ``manage_guild_pre_check_saying`` - the same Manage Server gate for any other node, refusing
  with a sentence the caller supplies.
- ``still_has_panel_access`` / ``ensure_panel_access`` - the re-check every press and form
  submit in an OPEN panel runs (2026-12-19). ``/admin panel`` checks access once, when it
  opens; without these a member who lost the role or Manage Server could keep saving from a
  panel that was still open.

Panel access is ADMIN-ONLY fleet-wide: there is no Mod tier, so the resolver returns
either "admin" or "none".

Backend reads go through the bindings seam (``settings/bindings.py``); those imports are lazy
(inside the functions) so ``bindings`` can import this module without a cycle.
"""

from __future__ import annotations

import logging

import discord

logger = logging.getLogger("AdminAuth")


async def resolve_panel_role_from_config(
    user,
    guild_id: int,
    *,
    admin_path: str = "roles.admin_role_ids",
) -> str:
    """Return "admin" | "none" from manage_guild + the configured admin role-id list."""
    perms = getattr(user, "guild_permissions", None)
    if perms is not None and perms.manage_guild:
        return "admin"

    from .settings.bindings import config_get  # lazy: avoid bindings<->auth import cycle

    admin_ids = {int(r) for r in (await config_get(guild_id, admin_path, default=[]) or [])}
    # @everyone's role id is the guild id, and every member holds it (discord.py puts it
    # in Member.roles). A stored @everyone would make the whole server an admin, so it
    # never grants access, whoever saved it (found 2026-11-21; the pickers refuse it).
    admin_ids.discard(int(guild_id))
    member_ids = {r.id for r in getattr(user, "roles", [])}

    if admin_ids & member_ids:
        return "admin"
    return "none"


async def manage_guild_pre_check(interaction, guild_id: int):
    """pre_check for role-access nodes: allow only members with Manage Server."""
    user = getattr(interaction, "user", None)
    perms = getattr(user, "guild_permissions", None)
    if perms is not None and perms.manage_guild:
        return None
    from .views.base import build_notice_layout
    return build_notice_layout(
        "Manage Server Required",
        "Only members with the **Manage Server** permission can change who has panel access.",
    )


def manage_guild_pre_check_saying(sentence: str):
    """Build a ``pre_check`` that allows only members with Manage Server, refusing with
    ``sentence`` under the same "Manage Server Required" title (added 2026-12-22).

    ``manage_guild_pre_check`` above words its refusal for the panel-access picker; this
    lets any other node (a server data wipe, say) use the same gate with words that fit
    it. Panel access through a role is not enough: only the Discord permission passes.
    """
    async def _pre_check(interaction, guild_id: int):
        user = getattr(interaction, "user", None)
        perms = getattr(user, "guild_permissions", None)
        if perms is not None and perms.manage_guild:
            return None
        from .views.base import build_notice_layout
        return build_notice_layout("Manage Server Required", sentence)

    return _pre_check


async def still_has_panel_access(interaction) -> bool:
    """Whether the member behind THIS interaction holds panel access right now.

    Resolved through the bot's ``bindings.resolve_panel_role``, exactly as ``/admin panel``
    resolves it when the panel opens, for ``interaction.user`` (a modal submit is checked
    on the submit's own user, never on the press that opened the form). Fails closed: no
    server, or a user that is not a server Member, is no access. Raises whatever the
    resolver raises (an unreadable config), so the caller can tell "no access" from
    "could not check".
    """
    guild_id = getattr(interaction, "guild_id", None)
    user = getattr(interaction, "user", None)
    if guild_id is None or not isinstance(user, discord.Member):
        return False
    from .settings.bindings import resolve_panel_role  # lazy: avoid bindings<->auth import cycle

    return await resolve_panel_role(user, int(guild_id)) == "admin"


async def ensure_panel_access(interaction, *, session=None, where: str = "admin panel") -> bool:
    """The re-check before an open panel acts on a press or a form submit.

    True: the member still has panel access, go ahead. False: the interaction has been
    answered privately and the caller must stop without writing anything:

    - access is gone: the member reads ``setup_notice.panel_access_lost_body`` and every
      panel they have open in this server is closed (``session`` too, when given) through
      the session's own expire path, as an idle timeout closes it;
    - the check itself failed (the resolver raised): the engine's failure notice, and
      the panel stays open, since nothing says the member lost access.
    """
    try:
        allowed = await still_has_panel_access(interaction)
    except Exception as exc:
        from .views.base import send_unhandled_failure_notice

        await send_unhandled_failure_notice(interaction, exc, f"panel access check ({where})")
        return False
    if allowed:
        return True

    from .setup_notice import PANEL_ACCESS_LOST_TITLE, panel_access_lost_body
    from .views.base import build_notice_layout
    from .views.panel_views import close_panel_sessions

    user = getattr(interaction, "user", None)
    user_id = getattr(user, "id", None)
    guild_id = getattr(interaction, "guild_id", None)
    logger.info(
        "Admin panel refused %s for user %s in guild %s: panel access is gone",
        where, user_id, guild_id,
    )
    notice = build_notice_layout(PANEL_ACCESS_LOST_TITLE, panel_access_lost_body())
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=notice, ephemeral=True)
        else:
            await interaction.response.send_message(view=notice, ephemeral=True)
    except discord.HTTPException as exc:
        logger.warning("Could not deliver the panel access notice: %s", exc)
    await close_panel_sessions(guild_id, user_id, also=session)
    return False
