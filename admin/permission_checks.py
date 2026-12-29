# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
Permission pre-checks for admin panel channel/role configuration.

Validates that the bot has the necessary Discord permissions before saving
a channel or role selection, preventing silent runtime failures.

Each check reads requirements from the calling PanelNode itself
(`required_channel_perms`, `requires_role_manage`) so different bots can
declare different perms per node without editing this module.
"""

import importlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

import discord

from .views.base import GRANT_PERMISSIONS_LABEL, build_failure_notice_layout, build_notice_layout
from .views.panel_engine import PanelNode

logger = logging.getLogger("AdminPermissions")


# -- Display Helpers --------------------------------------------------------

# Discord's own label for every permission, as Server Settings > Roles shows it (owner
# ruling 2026-12-20: permissions use Discord's wording, no exceptions). Kept equal to
# storage_engine/permissions/bits.DISPLAY_NAMES, which a test pins.
_PERM_DISPLAY_NAMES: dict[str, str] = {
    "create_instant_invite": "Create Invite",
    "kick_members": "Kick, Approve, and Reject Members",
    "ban_members": "Ban Members",
    "administrator": "Administrator",
    "manage_channels": "Manage Channels",
    "manage_guild": "Manage Server",
    "add_reactions": "Add Reactions",
    "view_audit_log": "View Audit Log",
    "priority_speaker": "Priority Speaker",
    "stream": "Video",
    "view_channel": "View Channels",
    "send_messages": "Send Messages",
    "send_tts_messages": "Send Text-to-Speech Messages",
    "manage_messages": "Manage Messages",
    "embed_links": "Embed Links",
    "attach_files": "Attach Files",
    "read_message_history": "Read Message History",
    "mention_everyone": "Mention @everyone, @here, and All Roles",
    "use_external_emojis": "Use External Emoji",
    "view_guild_insights": "View Server Insights",
    "connect": "Connect",
    "speak": "Speak",
    "mute_members": "Mute Members",
    "deafen_members": "Deafen Members",
    "move_members": "Move Members",
    "use_voice_activation": "Use Voice Activity",
    "change_nickname": "Change Nickname",
    "manage_nicknames": "Manage Nicknames",
    "manage_roles": "Manage Roles",
    "manage_webhooks": "Manage Webhooks",
    "manage_expressions": "Manage Expressions",
    "use_application_commands": "Use Application Commands",
    "request_to_speak": "Request to Speak",
    "manage_events": "Manage Events",
    "manage_threads": "Manage Threads",
    "create_public_threads": "Create Public Threads",
    "create_private_threads": "Create Private Threads",
    "use_external_stickers": "Use External Stickers",
    "send_messages_in_threads": "Send Messages in Threads",
    "use_embedded_activities": "Use Activities",
    "moderate_members": "Timeout Members",
    "view_creator_monetization_analytics": "View Server Subscription Insights",
    "use_soundboard": "Use Soundboard",
    "create_expressions": "Create Expressions",
    "create_events": "Create Events",
    "use_external_sounds": "Use External Sounds",
    "send_voice_messages": "Send Voice Messages",
    "set_voice_channel_status": "Set Voice Channel Status",
    "send_polls": "Create Polls",
    "use_external_apps": "Use External Apps",
    "pin_messages": "Pin Messages",
    "bypass_slowmode": "Bypass Slowmode",
}

# Where a channel's own permission settings name a permission differently. Kept equal to
# bits.CHANNEL_DISPLAY_NAMES.
_CHANNEL_DISPLAY_NAMES: dict[str, str] = {
    "view_channel": "View Channel",
    "manage_channels": "Manage Channel",
    "manage_roles": "Manage Permissions",
}

# discord.py's alias names, each read as the permission it names. Kept equal to
# bits.ALIASES.
_PERM_ALIASES: dict[str, str] = {
    "read_messages": "view_channel",
    "external_emojis": "use_external_emojis",
    "manage_permissions": "manage_roles",
    "manage_emojis": "manage_expressions",
    "manage_emojis_and_stickers": "manage_expressions",
    "external_stickers": "use_external_stickers",
    "create_polls": "send_polls",
}


def _display(perm: str, where: str = "server") -> str:
    """Return Discord's label for a permission attribute name.

    ``where`` is "server" (Server Settings > Roles: server-wide and role texts) or
    "channel" (a channel's permission settings: a text about one channel). A name in no
    table reads as itself with underscores as spaces, title-cased.
    """
    if where not in ("server", "channel"):
        raise ValueError(f"unknown display place {where!r}")
    perm = _PERM_ALIASES.get(perm, perm)
    if where == "channel" and perm in _CHANNEL_DISPLAY_NAMES:
        return _CHANNEL_DISPLAY_NAMES[perm]
    return _PERM_DISPLAY_NAMES.get(perm, perm.replace("_", " ").title())


def _as_result(error: str | None) -> tuple[bool, str | None]:
    """An internal check's outcome in the public ``(ok, error_message)`` shape."""
    return (True, None) if error is None else (False, error)


# -- Validation Hooks -------------------------------------------------------
#
# Each check is computed once by a private ``_*_check`` that returns
# ``(error_message or None, missing permission attribute names)``. The public
# ``check_*`` functions return the text, the ``*_missing_permissions`` functions
# return the names, so the wording and the names cannot drift apart. A refusal
# that no permission fixes (a deleted channel, a role above the bot) names
# nothing.

#: A picked channel or role that no longer exists. The permission core says the same
#: (``storage.permissions.evaluate`` ``CHANNEL_GONE_TEXT`` / ``ROLE_GONE_TEXT``, for
#: ``evaluate_setting(..., refuse_missing=True)``); a test pins the two together.
CHANNEL_GONE_TEXT = "Could not find that channel. It may have been deleted."
ROLE_GONE_TEXT = "Could not find that role. It may have been deleted."


def _channel_check(
    node: PanelNode, guild: discord.Guild, channel_id: int,
) -> tuple[str | None, list[str]]:
    """``check_channel_permissions`` as (error or None, missing names)."""
    required = node.required_channel_perms
    if not required:
        return None, []

    channel = guild.get_channel(channel_id)
    if channel is None:
        return CHANNEL_GONE_TEXT, []

    perms = channel.permissions_for(guild.me)
    missing = [name for name in required if not getattr(perms, name, False)]

    if not missing:
        return None, []

    missing_display = ", ".join(f"**{_display(p, 'channel')}**" for p in missing)
    return (
        f"The bot is missing permissions in <#{channel_id}>:\n"
        f"{missing_display}\n\n"
        f"Grant these permissions to the bot in that channel's settings, then try again."
    ), missing


def check_channel_permissions(
    node: PanelNode,
    guild: discord.Guild,
    channel_id: int,
) -> tuple[bool, str | None]:
    """Check that the bot has every permission listed on `node.required_channel_perms`
    inside the given channel.

    Inputs:
        node:       The channel_select PanelNode being saved. Reads
                    `node.required_channel_perms` (None or empty -> no check).
        guild:      Guild the channel belongs to.
        channel_id: Channel being assigned to this setting.

    Returns (True, None) if OK, (False, error_message) if any perm is missing.
    """
    return _as_result(_channel_check(node, guild, channel_id)[0])


def channel_missing_permissions(
    node: PanelNode, guild: discord.Guild, channel_id: int,
) -> list[str]:
    """The permission attribute names ``check_channel_permissions`` finds missing
    in the channel (in ``required_channel_perms`` order; empty when nothing is
    missing or the channel is gone)."""
    return _channel_check(node, guild, channel_id)[1]


def _bot_guild_check(guild: discord.Guild, permission: str) -> tuple[str | None, list[str]]:
    """``check_bot_guild_permission`` as (error or None, missing names)."""
    if getattr(guild.me.guild_permissions, permission, False):
        return None, []
    return (
        f"The bot is missing the **{_display(permission)}** server permission.\n\n"
        f"Grant it to the bot's role in Server Settings > Roles, then try again."
    ), [permission]


def check_bot_guild_permission(
    guild: discord.Guild,
    permission: str,
) -> tuple[bool, str | None]:
    """Check that the bot itself holds a server-wide permission.

    Used by create-entity flows (standard §11) to refuse at the button click -
    before the admin types anything - rather than failing after modal submit.
    ``permission`` is the attribute name on ``discord.Permissions``
    ("manage_roles", "manage_channels", ...).

    Returns (True, None) if OK, (False, error_message) otherwise.
    """
    return _as_result(_bot_guild_check(guild, permission)[0])


def bot_guild_missing_permissions(guild: discord.Guild, permission: str) -> list[str]:
    """``[permission]`` when ``check_bot_guild_permission`` refuses, else empty."""
    return _bot_guild_check(guild, permission)[1]


# -- Dangerous role permissions (owner ruling 2026-11-20) -------------------
#
# A role the bot hands out reaches members without an admin choosing each one:
# a member presses a button (a guide or board role toggle, a ping opt-in), joins
# the server (a starter role), or earns it. If that role carries one of these, the
# bot would be handing out moderator power. So a role carrying any of them is
# refused when it is picked for a bot-assigned setting, AND the bot refuses to
# give it out at the moment of assigning (a role can gain a permission after it
# was picked). Removing such a role is always allowed. The dashboard engine keeps
# the same list as bit values (discord_cache.DANGEROUS_ROLE_PERMISSIONS); a test
# pins the two together.

DANGEROUS_ROLE_PERMISSIONS: tuple[str, ...] = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
)

# Each dangerous permission's server label (where the admin would remove it from the role).
_DANGEROUS_LABELS: dict[str, str] = {p: _display(p) for p in DANGEROUS_ROLE_PERMISSIONS}


def dangerous_role_permissions(role: discord.Role) -> list[str]:
    """Readable names of the dangerous permissions ``role`` carries (empty if none)."""
    perms = role.permissions
    return [_DANGEROUS_LABELS[p] for p in DANGEROUS_ROLE_PERMISSIONS if getattr(perms, p, False)]


def _md_name(role: discord.Role) -> str:
    """A role's name for a markdown message: a ``*`` or ``_`` in it is shown as typed
    instead of turning the rest of the message bold or italic."""
    return discord.utils.escape_markdown(role.name)


def dangerous_role_message(role: discord.Role) -> str | None:
    """The refusal for a bot-assigned role that carries dangerous permissions, or None."""
    found = dangerous_role_permissions(role)
    if not found:
        return None
    return (
        f"**@{_md_name(role)}** has {', '.join(found)}, so the bot will not hand it out: "
        f"members would get those powers without an admin choosing them.\n\n"
        f"Pick a role without them, or remove them from the role in Server Settings > Roles."
    )


def _assignable_role_check(guild: discord.Guild, role_id: int) -> tuple[str | None, list[str]]:
    """``check_assignable_role`` as (error or None, missing names). Only the Manage
    Roles refusal names a permission: the other refusals are about the role."""
    if not guild.me.guild_permissions.manage_roles:
        return (
            "The bot is missing the **Manage Roles** server permission.\n\n"
            "Grant it in Server Settings > Roles, then try again."
        ), ["manage_roles"]

    role = guild.get_role(role_id)
    if role is None:
        return ROLE_GONE_TEXT, []

    if role.is_default():
        return (
            "**@everyone** cannot be used here - every member already has it, and "
            "Discord does not allow it to be assigned or removed.\n\n"
            "Pick a normal role instead."
        ), []

    if role.managed:
        return (
            f"**@{_md_name(role)}** is managed by an integration (a bot role, the "
            f"Server Booster role, or a subscription role), so Discord does not "
            f"allow anyone to assign it.\n\n"
            f"Pick a normal role instead."
        ), []

    # The dangerous rule comes BEFORE the hierarchy (owner, 2026-12-22; the permission
    # core's _assign_rules has the same order). A role with moderator powers that also
    # sits above the bot must never get "move the bot's role higher": following that
    # advice would only put the bot in a position to hand the powers out.
    dangerous = dangerous_role_message(role)
    if dangerous:
        return dangerous, []

    if role >= guild.me.top_role:
        bot_role = guild.me.top_role
        return (
            f"The bot's highest role must be **above** **@{_md_name(role)}** in the role hierarchy.\n\n"
            f"**@{_md_name(role)}** is at position {role.position}, but the bot's top role "
            f"(**@{_md_name(bot_role)}**) is at position {bot_role.position}.\n"
            f"Move the bot's role higher in Server Settings > Roles."
        ), []

    return None, []


def check_assignable_role(
    guild: discord.Guild,
    role_id: int,
) -> tuple[bool, str | None]:
    """Check unconditionally that the bot could assign the given role to a member.

    This is the whole "requires_role_manage" rule set, independent of any node, so
    flows that always need it (a dict_editor whose values are roles) can call it
    directly. `check_role_permissions` delegates here once a node opts in.

    Rejects, in order: no Manage Roles server permission, a role that no longer
    exists, @everyone, an integration-managed role (bot roles, the booster role -
    Discord never lets anyone assign these), a role carrying a
    DANGEROUS_ROLE_PERMISSIONS permission (added 2026-11-20, moved ahead of the
    hierarchy 2026-12-22), and a role that is not below the bot's top role.

    Returns (True, None) if OK, (False, error_message) otherwise.
    """
    return _as_result(_assignable_role_check(guild, role_id)[0])


def assignable_role_missing_permissions(guild: discord.Guild, role_id: int) -> list[str]:
    """``["manage_roles"]`` when ``check_assignable_role`` refuses for want of the
    Manage Roles server permission, else empty."""
    return _assignable_role_check(guild, role_id)[1]


def check_delegation_role(
    guild: discord.Guild,
    role_id: int,
) -> tuple[bool, str | None]:
    """Check that a role is a sane target for DELEGATION (access/permission lists).

    For roles the bot never assigns - it only checks membership (panel access,
    command access). The hierarchy rule deliberately does NOT apply: admin and
    staff roles normally sit above every bot, and blocking them would break the
    setting's primary purpose. What IS rejected:

    - a role that no longer exists,
    - **@everyone** - every member holds it, so delegating to it silently grants
      the permission to the whole server,
    - an integration-managed role (bot roles, Server Booster, subscription
      roles) - Discord grants these automatically, so membership is not under
      the admins' control and the delegation self-extends.

    Returns (True, None) if OK, (False, error_message) otherwise.
    """
    role = guild.get_role(role_id)
    if role is None:
        return False, ROLE_GONE_TEXT

    if role.is_default():
        return False, (
            "**@everyone** cannot be used here - every member holds it, so this "
            "would grant access to the entire server.\n\n"
            "Pick a normal role instead."
        )

    if role.managed:
        return False, (
            f"**@{_md_name(role)}** is managed by an integration (a bot role, the "
            f"Server Booster role, or a subscription role). Discord grants it "
            f"automatically, so access through it would not be under your "
            f"control.\n\nPick a normal role instead."
        )

    return True, None


def check_role_permissions(
    node: PanelNode,
    guild: discord.Guild,
    role_id: int,
) -> tuple[bool, str | None]:
    """Check that the bot can manage the given role when the node opts in.

    Inputs:
        node:    The role_select PanelNode being saved. When
                 `node.requires_role_manage` is False, the check is skipped.
        guild:   Guild the role belongs to.
        role_id: Role being assigned to this setting.

    Returns (True, None) if OK, (False, error_message) if the bot lacks the
    Manage Roles server perm, the role is unassignable by anyone (@everyone or
    integration-managed), or the role outranks the bot's top role.
    """
    return _as_result(_role_check(node, guild, role_id)[0])


def _role_check(node: PanelNode, guild: discord.Guild, role_id: int) -> tuple[str | None, list[str]]:
    """``check_role_permissions`` as (error or None, missing names)."""
    if not node.requires_role_manage:
        return None, []
    return _assignable_role_check(guild, role_id)


def role_missing_permissions(node: PanelNode, guild: discord.Guild, role_id: int) -> list[str]:
    """The permission names ``check_role_permissions`` finds missing (the Manage
    Roles server permission, or nothing)."""
    return _role_check(node, guild, role_id)[1]


# -- Whole-feature checks (2026-12-17) --------------------------------------
#
# The checks above run when ONE value is saved. A feature can still be switched
# on, or left on, while the bot cannot do its job: the permission was removed
# after the channel was picked, or the feature was enabled later through a
# different screen. `feature_permission_problems` re-runs the same per-node
# declarations against what is STORED, so the enable press and the feature's
# own page can say so. It only reports missing permissions: a stored channel or
# role that no longer exists is skipped, because that is a "not configured"
# problem the feature's own summary already covers.

def check_guild_permissions(
    node: PanelNode,
    guild: discord.Guild,
) -> tuple[bool, str | None]:
    """Check that the bot holds every server-wide permission listed on
    ``node.required_guild_perms`` (None or empty -> no check).

    For features that need a permission no picked channel carries, such as
    Kick Members. Returns (True, None) if OK, (False, error_message) otherwise.
    """
    return _as_result(_guild_check(node, guild)[0])


def _guild_check(node: PanelNode, guild: discord.Guild) -> tuple[str | None, list[str]]:
    """``check_guild_permissions`` as (error or None, missing names)."""
    required = node.required_guild_perms
    if not required:
        return None, []
    perms = guild.me.guild_permissions
    missing = [name for name in required if not getattr(perms, name, False)]
    if not missing:
        return None, []
    missing_display = ", ".join(f"**{_display(p)}**" for p in missing)
    return (
        f"The bot is missing server permissions:\n"
        f"{missing_display}\n\n"
        f"Grant them to the bot's role in Server Settings > Roles, then try again."
    ), missing


def guild_missing_permissions(node: PanelNode, guild: discord.Guild) -> list[str]:
    """The ``required_guild_perms`` names ``check_guild_permissions`` finds missing."""
    return _guild_check(node, guild)[1]


def _as_id(raw) -> int | None:
    """A stored snowflake as an int, or None for anything that is not one."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# One problem found by the whole-feature check: its text and the permission
# attribute names it is about (empty when no permission fixes it, or when it came
# from a bot-owned check that only returns text).
_Problem = tuple[str, tuple[str, ...]]


async def _node_permission_report(node: PanelNode, guild: discord.Guild) -> list[_Problem]:
    """Problems for one node's own declarations against its stored values."""
    problems: list[_Problem] = []

    def _add(found: tuple[str | None, list[str]]) -> None:
        err, missing = found
        if err is not None:
            problems.append((err, tuple(missing)))

    _add(_guild_check(node, guild))

    if node.kind == "channel_select" and node.required_channel_perms and node.get_values:
        for raw in await node.get_values(guild.id) or []:
            channel_id = _as_id(raw)
            if channel_id is None or guild.get_channel(channel_id) is None:
                continue
            _add(_channel_check(node, guild, channel_id))

    elif node.kind == "role_select" and node.requires_role_manage and node.get_values:
        for raw in await node.get_values(guild.id) or []:
            role_id = _as_id(raw)
            if role_id is None or guild.get_role(role_id) is None:
                continue
            _add(_role_check(node, guild, role_id))

    elif node.kind == "dict_editor" and node.dict_get_values:
        channel_keys = node.dict_key_kind == "channel" and bool(node.required_channel_perms)
        role_values = node.dict_value_kind == "role"
        if channel_keys or role_values:
            entries = await node.dict_get_values(guild.id) or {}
            for key, value in entries.items():
                if channel_keys:
                    channel_id = _as_id(key)
                    if channel_id is not None and guild.get_channel(channel_id) is not None:
                        _add(_channel_check(node, guild, channel_id))
                if role_values:
                    role_id = _as_id(value)
                    if role_id is not None and guild.get_role(role_id) is not None:
                        _add(_assignable_role_check(guild, role_id))

    return problems


async def _feature_permission_report(node: PanelNode, guild: discord.Guild) -> list[_Problem]:
    """Every problem ``feature_permission_problems`` reports, with the permission
    names each one is about, in child order (duplicates not yet removed)."""
    problems = await _node_permission_report(node, guild)
    if node.kind == "menu":
        for child in node.children.values():
            if child.kind == "menu":
                continue
            problems.extend(await _node_permission_report(child, guild))
    for extra in node.permission_requires or ():
        if isinstance(extra, PanelNode):
            problems.extend(await _feature_permission_report(extra, guild))
        else:
            texts = await extra(guild) or []
            names = tuple(await _callable_missing(extra, guild)) if texts else ()
            problems.extend((text, names) for text in texts)
    return problems


async def _callable_missing(check, guild: discord.Guild) -> set[str]:
    """The permission names a bot-owned check callable declares through its
    optional ``missing_permissions`` attribute (async (guild) -> names), or an
    empty set for a callable without one (text only, as before 2026-12-20)."""
    names_of = getattr(check, "missing_permissions", None)
    if names_of is None:
        return set()
    return set(await names_of(guild) or ())


async def feature_permission_problems(node: PanelNode, guild: discord.Guild) -> list[str]:
    """Every permission the bot is missing for a feature's STORED settings.

    Inputs:
        node:  The feature's node: a menu (its own ``required_guild_perms`` plus
               every direct child's declarations) or a single leaf.
        guild: Guild being checked.

    Reads each child's stored value through its own getter and runs the same
    checks a save runs (``required_channel_perms``, ``requires_role_manage``,
    ``required_guild_perms``, a dict_editor's channel keys and role values).
    Child menus are not descended into: a nested menu is its own feature with
    its own switch. What the feature needs from elsewhere in the panel is named
    in ``node.permission_requires``: each PanelNode there is checked as a feature
    of its own (so a whole menu may be named), each callable is awaited with the
    guild and returns its problems. Returns the problems in child order, without
    duplicates; an empty list means nothing is missing. A getter that raises is
    not caught here: the caller decides what an unreadable setting means.
    """
    report = await _feature_permission_report(node, guild)
    return list(dict.fromkeys(text for text, _names in report))


async def feature_missing_permissions(node: PanelNode, guild: discord.Guild) -> set[str]:
    """The permission attribute names behind ``feature_permission_problems``.

    Same reads and the same rules, so a feature with no problems names nothing.
    A problem from a bot-owned ``permission_requires`` callable names what the
    callable's optional ``missing_permissions`` attribute (async (guild) ->
    names) returns, and nothing without one. Raises when a getter raises, like
    the text check.
    """
    report = await _feature_permission_report(node, guild)
    return {name for _text, names in report for name in names}


def join_permission_problems(problems: list[str]) -> str:
    """Several problem messages as one notice body (plain paragraphs)."""
    return "\n\n".join(problems)


def requirement(
    key: str,
    *,
    guild_perms: list[str] | None = None,
    channel_perms: list[str] | None = None,
    get_channels=None,
) -> PanelNode:
    """A node that only carries a permission need, for the whole-feature check.

    For a need no panel node declares: a server-wide permission one switch uses
    (``guild_perms``), or an extra permission in a channel another node stores
    (``channel_perms`` with ``get_channels``, async (guild_id) -> list of ids).
    Never placed in a panel tree; pass it to ``switch_on_validator`` or
    ``feature_permission_problems``.
    """
    return PanelNode(
        key=key, label=key,
        kind="channel_select" if channel_perms else "requirement",
        required_guild_perms=list(guild_perms) if guild_perms else None,
        required_channel_perms=list(channel_perms) if channel_perms else None,
        get_values=get_channels,
    )


def switch_on_validator(get_current, *checks, on_value: str = "true"):
    """A ``value_validator`` for a single on/off option_select.

    Inputs:
        get_current: async (guild_id) -> the stored selection (a list).
        checks:      What switching on needs. Each is a PanelNode (checked with
                     ``feature_permission_problems``: a real panel leaf, a menu,
                     or a ``requirement``), or an async (guild) -> list[str] of
                     problems for a need that depends on other settings.
        on_value:    The option value that means "on".

    The returned validator refuses the save only when the switch goes from off
    to ``on_value`` and a check finds a missing permission. Already on, or
    switching off, is never refused.

    The validator carries ``missing_permissions``: async (guild, values) -> the
    permission names behind its refusal (``feature_missing_permissions`` of
    each PanelNode check; a callable check names what its own optional
    ``missing_permissions`` attribute, async (guild) -> names, returns, and
    nothing without one), which the cog reads for the grant link.
    """
    async def _switching_on(guild: discord.Guild, values: list) -> bool:
        if not values or str(values[0]) != on_value:
            return False
        return on_value not in {str(v) for v in await get_current(guild.id) or []}

    async def _validate(guild: discord.Guild, values: list) -> str | None:
        if not await _switching_on(guild, values):
            return None
        problems: list[str] = []
        for check in checks:
            if isinstance(check, PanelNode):
                problems.extend(await feature_permission_problems(check, guild))
            else:
                problems.extend(await check(guild) or [])
        return join_permission_problems(list(dict.fromkeys(problems))) or None

    async def _missing(guild: discord.Guild, values: list) -> set[str]:
        if not await _switching_on(guild, values):
            return set()
        names: set[str] = set()
        for check in checks:
            if isinstance(check, PanelNode):
                names |= await feature_missing_permissions(check, guild)
            else:
                names |= await _callable_missing(check, guild)
        return names

    _validate.missing_permissions = _missing
    return _validate


def feature_enable_validator(features: dict[str, PanelNode], get_enabled):
    """A ``value_validator`` for an option_select that switches features on and off.

    Inputs:
        features:    {option value: that feature's PanelNode}. Options without an
                     entry are never checked.
        get_enabled: async (guild_id) -> the option values enabled right now.

    The returned validator refuses the save when a feature that is being
    switched ON (picked now, not enabled before) has a permission problem, with
    the same wording the feature's own Enable button gives. Features already on
    are left alone, so an unrelated change on the same screen is never blocked
    by an old problem.

    The validator carries ``missing_permissions``: async (guild, values) -> the
    permission names behind its refusal (``feature_missing_permissions`` of
    each feature being switched on), which the cog reads for the grant link.
    """
    async def _switched_on(guild: discord.Guild, values: list) -> list[PanelNode]:
        already = {str(v) for v in await get_enabled(guild.id) or []}
        switched: list[PanelNode] = []
        for value in values:
            feature = features.get(str(value))
            if feature is None or str(value) in already:
                continue
            switched.append(feature)
        return switched

    async def _validate(guild: discord.Guild, values: list) -> str | None:
        problems: list[str] = []
        for feature in await _switched_on(guild, values):
            found = await feature_permission_problems(feature, guild)
            if found:
                problems.append(f"**{feature.label}** cannot be enabled yet.")
                problems.extend(found)
        return join_permission_problems(list(dict.fromkeys(problems))) or None

    async def _missing(guild: discord.Guild, values: list) -> set[str]:
        names: set[str] = set()
        for feature in await _switched_on(guild, values):
            names |= await feature_missing_permissions(feature, guild)
        return names

    _validate.missing_permissions = _missing
    return _validate


# -- Grant links (2026-12-20) -----------------------------------------------
#
# Listing sites (top.gg) want a bot installed with few permissions and asking
# for more when a feature needs them. A refusal that names a permission the bot
# lacks SERVER-WIDE can offer a link to Discord's authorize page for that
# server, which re-authorizes the bot with its current role permissions plus the
# missing ones. Opt-in per bot: ``PERMISSION_GRANT_LINKS = True`` in
# ``admin/settings/bindings.py``. Unset or False leaves every notice and page
# exactly as it was.

GRANT_LINK_SENTENCE = "Someone with Manage Server can grant the missing server permissions with the button below."

_AUTHORIZE_URL = (
    "https://discord.com/oauth2/authorize?client_id={client_id}"
    "&scope=bot+applications.commands&permissions={permissions}"
    "&guild_id={guild_id}&disable_guild_select=true"
)


def permission_grant_links_enabled() -> bool:
    """True when the bot opted in with ``PERMISSION_GRANT_LINKS = True`` in its
    bindings seam. Read lazily, like ``views.base.support_invite_url``, so a bot
    whose bindings predate the name keeps working. Never raises."""
    try:
        from .settings import bindings  # lazy: optional seam value
        return getattr(bindings, "PERMISSION_GRANT_LINKS", False) is True
    except Exception:
        return False


def grant_permissions_url(guild: discord.Guild, missing, client_id) -> str | None:
    """Discord's authorize link that grants the bot what ``missing`` names, or None.

    Inputs:
        guild:     The server the link is for (``guild_id`` with the server
                   picker locked).
        missing:   Permission attribute names (``discord.Permissions``) a check
                   found missing. Only those the bot lacks SERVER-WIDE
                   (``guild.me.guild_permissions``) can be granted by a link; a
                   name Discord does not know is ignored.
        client_id: The bot's application id. Falsy -> None.

    Returns None when nothing in ``missing`` is lacking server-wide: the problem
    is then a channel or category overwrite, which the refusal text already
    tells the admin to fix. Otherwise the requested permissions are the bot's
    managed role permissions (``guild.self_role``, 0 without one) plus the
    missing ones, because re-authorizing sets that role to exactly what is
    requested and must not take away what it already has.
    """
    if not client_id:
        return None
    server_wide = guild.me.guild_permissions
    wanted = 0
    for name in dict.fromkeys(missing or ()):
        if getattr(server_wide, name, False):
            continue
        try:
            wanted |= discord.Permissions(**{name: True}).value
        except TypeError:
            continue
    if not wanted:
        return None
    role = getattr(guild, "self_role", None)
    current = role.permissions.value if role is not None else 0
    return _AUTHORIZE_URL.format(
        client_id=client_id, permissions=current | wanted, guild_id=guild.id,
    )


#: The most characters Discord takes in a link button's address.
_MAX_BUTTON_URL = 512


def usable_grant_link(url) -> str | None:
    """``url`` when it is a Grant permissions link a notice can draw (Discord's authorize
    page, as ``grant_permissions_url`` and ``verdict_grant_link`` build it), else None. For
    a link that bot-owned code hands to the engine (``PanelNode.upload_check``)."""
    if not isinstance(url, str) or len(url) > _MAX_BUTTON_URL:
        return None
    return url if url.startswith(_AUTHORIZE_URL.partition("?")[0] + "?") else None


def with_grant_sentence(body: str) -> str:
    """``body`` followed by ``GRANT_LINK_SENTENCE``, for a notice that shows the link."""
    return f"{body}\n\n{GRANT_LINK_SENTENCE}" if body else GRANT_LINK_SENTENCE


# -- Manifest-backed features (2026-12-20, opt-in) ---------------------------
#
# The fleet permission system's panel half (vault: 02 - EmpireSystems/Permission
# System Design.md, section 3). A bot that declares its features once in a
# permission manifest (storage/settings/permissions.py ``MANIFEST``, read
# through the storage engine's evaluator ``storage.permissions``) gets every
# panel check from that one declaration, with its text and the permission names
# behind it, so every server-wide gap carries the Grant permissions link:
#
#   - the Enable refusal of a menu with ``PanelNode.permission_feature``;
#   - that page's "Missing permissions" note while the feature is on, its
#     warnings (optional permissions, a ping that would be dropped) and its open
#     runtime incident (``PermissionIncidents``), as notice blocks of their own;
#   - the save checks of its pickers that name ``permission_setting``;
#   - the panel home's "Needs attention" line;
#   - ``permission_gate`` for slash commands and ``flow.PanelFlow.refuse``.
#
# It is on only when ALL of these are present, and every function below is a
# no-op (or answers "not adopted") otherwise, so a bot without them is
# untouched:
#   - ``storage/settings/permissions.py`` defining ``MANIFEST``;
#   - ``PERMISSION_VALUES`` in ``admin/settings/bindings.py`` (async
#     ``(guild_id, paths) -> {dotted path: stored value}``);
#   - a node naming a manifest feature in ``permission_feature``.
# ``PERMISSION_INCIDENTS`` (``() -> PermissionIncidents | None``) in the same
# bindings turns on the incident notices and the "Needs attention" line.
#
# The grant link here is not gated on ``PERMISSION_GRANT_LINKS``: declaring a
# manifest is the opt-in, and the design gives every server-wide gap the
# button. It needs the application id and the bot's managed role permissions
# (``GuildFacts.self_role_perms``; None when they cannot be known, and then
# there is no link, because a link requesting only the missing permissions
# would replace that role's permissions with them).
#
# The core and the manifest are imported lazily by module name, because the
# engine master is tested without a ``storage`` package; tests point these
# names at the master's own package.

_CORE_PACKAGE = "storage.permissions"
_FACTS_MODULE = "storage.permissions.discord_facts"
_MANIFEST_MODULE = "storage.settings.permissions"
#: The runtime guard (2026-12-21): incident clears go through its per-key write
#: ordering, so a clear never overtakes a record still being written in the background.
_GUARD_MODULE = "storage.permissions.guard"

#: Title of a feature page's warnings block.
FEATURE_WARNINGS_TITLE = "Permission warnings"
#: Title of a feature page's runtime incident block.
FEATURE_INCIDENT_TITLE = "Missing permissions"
#: Title of the slash-command gate's notice (TheHost's game gate's words).
PERMISSION_GATE_TITLE = "Missing Bot Permissions"


def _optional_module(name: str):
    """The module ``name``, or None when it (or a package above it) does not
    exist. Any other import failure is a real defect in the module: logged
    with its traceback, and None, so a broken manifest never takes the panel
    down with it."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        absent = exc.name or ""
        if absent and (name == absent or name.startswith(absent + ".")):
            return None
        logger.exception("Could not import %s", name)
        return None
    except Exception:
        logger.exception("Could not import %s", name)
        return None


def _seam_binding(name: str):
    """An optional value from the bot's ``admin/settings/bindings.py``, or None.
    Read lazily, like ``permission_grant_links_enabled``. Never raises."""
    try:
        from .settings import bindings  # lazy: optional seam values
    except Exception:
        return None
    return getattr(bindings, name, None)


def permission_core():
    """The storage engine's permission core (``storage.permissions``), or None."""
    return _optional_module(_CORE_PACKAGE)


def permission_manifest():
    """The bot's permission manifest (``storage.settings.permissions.MANIFEST``),
    or None when the bot has none."""
    module = _optional_module(_MANIFEST_MODULE)
    return getattr(module, "MANIFEST", None) if module is not None else None


def guild_facts(guild: discord.Guild):
    """``GuildFacts(guild)`` from the core's discord.py adapter, or None."""
    module = _optional_module(_FACTS_MODULE)
    if module is None:
        return None
    return module.GuildFacts(guild)


def cog_client_id(cog) -> Any:
    """The bot's application id for grant links, or None (``cog`` may be None)."""
    return getattr(getattr(cog, "bot", None), "application_id", None)


def node_feature(node: PanelNode, parent: Optional[PanelNode] = None) -> Optional[str]:
    """The manifest feature key that governs ``node``'s permission checks, or None
    when the node keeps the older hand-wired checks.

    The node's own ``permission_feature``, else ``parent``'s (a picker inherits
    its menu's). None unless the bot has a manifest naming that feature, a
    ``PERMISSION_VALUES`` binding and the core. A node without the field returns
    None before anything is imported. A key the manifest lacks is a defect in the
    bot's panel tree: logged, and the older checks keep running."""
    key = getattr(node, "permission_feature", None)
    if not key and parent is not None:
        key = getattr(parent, "permission_feature", None)
    if not key:
        return None
    manifest = permission_manifest()
    if manifest is None or _seam_binding("PERMISSION_VALUES") is None or permission_core() is None:
        return None
    if key not in manifest.features:
        logger.error(
            "Panel node %s names permission feature %r, which the manifest does not declare",
            getattr(node, "key", "?"), key,
        )
        return None
    return key


def save_feature(node: PanelNode, parent: Optional[PanelNode] = None) -> Optional[str]:
    """``node_feature`` for a picker save: only a picker that names the setting it
    saves (``permission_setting``) is checked through the manifest."""
    if not getattr(node, "permission_setting", None):
        return None
    return node_feature(node, parent)


@dataclass
class _FeatureState:
    """One read of what a feature check needs: the core, the manifest, Discord's
    facts and the stored values of every setting in the feature's chain."""

    core: Any
    manifest: Any
    key: str
    facts: Any
    values: dict


async def _feature_state(key: str, guild: discord.Guild, *,
                         setting: Optional[str] = None) -> Optional[_FeatureState]:
    """Read everything a check of ``key`` needs, or None when anything is missing
    or a read fails (logged). Never raises.

    With ``setting``, also the settings of every feature that reads it (for
    ``evaluate_setting``, which asks whether those features are on)."""
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    if core is None or manifest is None or reader is None:
        return None
    try:
        facts = guild_facts(guild)
        if facts is None:
            return None
        chain = list(manifest.ensure_valid().chain(key))
        if setting is not None:
            for other in manifest.features:
                other_chain = manifest.chain(other)
                if any(setting in item.settings() for item in other_chain):
                    chain.extend(other_chain)
        paths = list(dict.fromkeys(path for feature in chain for path in feature.settings()))
        values = await reader(guild.id, paths)
    except Exception:
        logger.exception("Could not read the permission settings of %s in guild %s", key, guild.id)
        return None
    return _FeatureState(core, manifest, key, facts, dict(values or {}))


def _self_role_perms(facts) -> Optional[int]:
    try:
        return facts.self_role_perms() if facts is not None else None
    except Exception:
        logger.warning("Could not read the bot's role permissions", exc_info=True)
        return None


def _verdict_link(verdict, guild: discord.Guild, client_id, facts, *, include_warnings: bool = False) -> Optional[str]:
    """``verdict.grant_url`` for this server, or None. Never raises."""
    if not client_id:
        return None
    try:
        return verdict.grant_url(
            client_id, guild.id, _self_role_perms(facts), include_warnings=include_warnings,
        )
    except Exception:
        logger.warning("Could not build a grant link", exc_info=True)
        return None


def verdict_body(verdict, *, lead: Optional[str] = None) -> str:
    """The notice body for a verdict: its problems, or its warnings when nothing is
    refused, after ``lead`` (a sentence ending in a colon) when given."""
    body = verdict.text() if not verdict.ok else verdict.warning_text()
    return f"{lead} {body}" if lead else body


def verdict_notice(
    title: str, verdict, guild: discord.Guild, client_id, *,
    facts=None, lead: Optional[str] = None,
) -> discord.ui.LayoutView:
    """``build_notice_layout`` for a verdict: its text (``verdict_body``), plus the
    grant sentence and a Grant permissions link button when anything in it is
    missing server-wide. A refusal's button grants what the refusal lacks; a
    warnings-only verdict's button grants what the warnings lack."""
    body = verdict_body(verdict, lead=lead)
    url = verdict_grant_link(verdict, guild, client_id, facts=facts)
    if url is None:
        return build_notice_layout(title, body)
    return build_notice_layout(title, with_grant_sentence(body), link_url=url)


def verdict_grant_link(verdict, guild: discord.Guild, client_id, *, facts=None) -> Optional[str]:
    """The Grant permissions link ``verdict_notice`` puts on a verdict's notice, for a
    screen that draws its own button (2026-12-21, ``PanelFlow.grant_link_for``): what
    a refusal lacks server-wide, or what a warnings-only verdict's warnings lack. None
    when nothing in it is fixable by a grant, there is no client id, or the bot's role
    permissions cannot be known. ``facts`` defaults to the server's ``GuildFacts``.
    Never raises."""
    if facts is None:
        try:
            facts = guild_facts(guild)
        except Exception:
            facts = None
    return _verdict_link(verdict, guild, client_id, facts, include_warnings=verdict.ok)


async def feature_verdict(
    feature_key: str, guild: discord.Guild, *, overrides: Optional[Mapping] = None,
):
    """The core's ``evaluate`` of one feature in one server: its stored values (with
    ``overrides``, dotted path -> about-to-be-saved value, laid over them) against
    Discord's facts. None when the bot has no manifest or a read failed (logged)."""
    state = await _feature_state(feature_key, guild)
    if state is None:
        return None
    values = dict(state.values)
    values.update(dict(overrides or {}))
    try:
        return state.core.evaluate(state.manifest, feature_key, values, state.facts)
    except Exception:
        logger.exception("Permission check of %s failed in guild %s", feature_key, guild.id)
        return None


# -- Enable ------------------------------------------------------------------

def _toggle_switch(feature, node: PanelNode):
    """The manifest switch a menu's toggle sets: the one at the node's
    ``permission_setting``, else the feature's last switch (a sub-feature's own
    switch comes after its parent's, as in the manifest reference). None for a
    feature with no switch, which is always on and so never switched on."""
    if not feature.when:
        return None
    setting = getattr(node, "permission_setting", None)
    if setting:
        for switch in feature.when:
            if switch.path == setting:
                return switch
        logger.error(
            "Panel node %s names permission_setting %r, which is not a switch of feature %r",
            node.key, setting, feature.key,
        )
    return feature.when[-1]


async def feature_switch_on_refusal(
    cog, node: PanelNode, feature_key: str, guild: discord.Guild,
) -> Optional[discord.ui.LayoutView]:
    """The "Cannot Enable" notice for switching ``feature_key`` on from ``node``'s
    toggle, or None to let it through.

    ``evaluate_switch_on`` semantics: only off to on is checked, against what is
    stored, so an unrelated problem never blocks switching off. A read or check
    that fails refuses with the engine's failure notice, as the older check
    does, since the switch could not be checked.

    For a bot opted in with ``PERMISSION_READINESS`` (round E3, 2026-12-22) the press
    is judged exactly as the readiness note judged it before the press: the core's
    ``evaluate_switch_path_on`` over the toggle's switch (every feature that switch
    starts, a sub-switch on its own needs while its master is off), so a switch the
    page did not grey out is never refused for a permission, and one it greyed out is
    refused for the same reasons. A bot without readiness keeps the older check of the
    node's own feature."""
    failure = build_failure_notice_layout("Failed to update", f"Could not update **{node.label}**.")
    state = await _feature_state(feature_key, guild)
    if state is None:
        return failure
    try:
        switch = _toggle_switch(state.manifest.feature(feature_key), node)
        if switch is None:
            return None
        if readiness_enabled():
            reader = _seam_binding("PERMISSION_VALUES")
            paths = list(dict.fromkeys([
                *state.core.switch_path_settings(state.manifest, switch.path),
                *state.core.switch_ready_settings(state.manifest, switch.path),
            ]))
            values = dict(state.values)
            values.update(dict(await reader(guild.id, paths) or {}))
            verdict = state.core.evaluate_switch_path_on(
                state.manifest, switch.path, values, switch.on[0], state.facts,
            )
        else:
            values = state.values
            verdict = state.core.evaluate_switch_on(
                state.manifest, feature_key, values, {switch.path: switch.on[0]}, state.facts,
            )
        verdict = _with_required(state.core, state.manifest, verdict, values,
                                 {switch.path: switch.on[0]})
    except Exception:
        logger.exception("Permission check of %s failed in guild %s", feature_key, guild.id)
        return failure
    if verdict.ok:
        return None
    return verdict_notice("Cannot Enable", verdict, guild, cog_client_id(cog), facts=state.facts)


def _with_required(core, manifest, verdict, old_values, new_values):
    """``verdict`` with the ``Required`` settings this save's switch going on leaves
    unset in front of it (the core's ``evaluate_required``, 2026-12-21): an admin picks
    or creates the setting first. ``verdict`` itself, unchanged, when nothing is unset,
    which is every save of a bot whose manifest declares no ``required``."""
    check = getattr(core, "evaluate_required", None)
    if check is None:
        return verdict
    required = check(manifest, old_values, new_values)
    if required.ok:
        return verdict
    return core.Verdict.merge(required, verdict)


# -- The page ----------------------------------------------------------------

def _incident_store():
    """The bot's ``PermissionIncidents`` (``PERMISSION_INCIDENTS()``), or None."""
    factory = _seam_binding("PERMISSION_INCIDENTS")
    if not callable(factory):
        return None
    try:
        return factory()
    except Exception:
        logger.warning("PERMISSION_INCIDENTS failed", exc_info=True)
        return None


async def _open_incidents(guild: discord.Guild) -> list:
    """The server's open incidents (empty without a store or on any failure)."""
    store = _incident_store()
    if store is None:
        return []
    try:
        docs = await store.open_for(guild.id)
    except Exception:
        logger.warning("Could not read permission incidents for guild %s", guild.id, exc_info=True)
        return []
    return [doc for doc in docs or () if isinstance(doc, Mapping) and doc.get("feature")]


def _is_per_target(feature_key: str, manifest=None) -> bool:
    """True when ``feature_key`` keeps its incidents per target (``Feature.per_target``,
    2026-12-21). False without a manifest or on any failure."""
    try:
        manifest = manifest if manifest is not None else permission_manifest()
        return bool(manifest is not None and manifest.is_per_target(feature_key))
    except Exception:
        return False


async def clear_feature_incident(guild: discord.Guild, feature_key: str, target=None) -> None:
    """Close ``feature_key``'s open incident in this server. Never raises.

    ``target`` (2026-12-21): only that target's record of a ``per_target`` feature.
    Without it, such a feature closes EVERY record it has (``clear_every_target``),
    since the caller is closing the feature; any other feature its one record, as
    before."""
    store = _incident_store()
    if store is None:
        return
    try:
        if target is not None:
            await store.clear(guild.id, feature_key, target=target)
        elif _is_per_target(feature_key) and callable(getattr(store, "clear_every_target", None)):
            await store.clear_every_target(guild.id, feature_key)
        else:
            await store.clear(guild.id, feature_key)
    except Exception:
        logger.warning("Could not clear the %s incident in guild %s", feature_key, guild.id, exc_info=True)


def permission_guard():
    """The storage engine's runtime guard (``storage.permissions.guard``), or None."""
    return _optional_module(_GUARD_MODULE)


async def _clear_incident_keys(guild: discord.Guild, keys) -> None:
    """Close each of ``keys``' incidents in this server through the bot's
    ``PERMISSION_INCIDENTS`` store, in order through the runtime guard's per-key write
    ordering (directly when the guard cannot be imported). Nothing without the store.
    Never raises."""
    keys = list(dict.fromkeys(keys or ()))
    if not keys:
        return
    store = _incident_store()
    if store is None:
        return
    guard = permission_guard()
    if guard is None:
        for key in keys:
            await clear_feature_incident(guild, key)
        return
    # A per-target feature (2026-12-21) closes every target: the guard reads that from
    # the manifest handed here (the call is unchanged for every other feature).
    manifest = permission_manifest()
    keyed = {"manifest": manifest} if any(_is_per_target(k, manifest) for k in keys) else {}
    try:
        await guard.clear_incidents(guild, keys, store=store, **keyed)
    except Exception:
        logger.warning("Could not clear the %s incidents in guild %s", keys, guild.id, exc_info=True)


def _switch_off_keys(manifest, path: str, value, fallback: Optional[str] = None) -> list:
    """The features whose incident closes when ``value`` is saved at ``path``
    (``Manifest.incidents_cleared_by_switch``), or ``[fallback]`` when the manifest
    cannot say. Never raises."""
    try:
        return list(manifest.incidents_cleared_by_switch(path, value))
    except Exception:
        logger.warning("Could not read the features of switch %s", path, exc_info=True)
        return [fallback] if fallback else []


async def clear_switch_off_incidents(guild: discord.Guild, path: str, value) -> list:
    """A switch saved OFF closes the incidents of every feature it switched off
    (2026-12-21, owner ruling): ``Manifest.incidents_cleared_by_switch(path, value)``,
    every feature with a ``when`` switch at ``path`` that ``value`` leaves off, except
    those that ``keep_incident_when_off``. Nothing when ``value`` turns it on, or without
    a manifest. Call only after the save went through. Returns the keys; never raises."""
    manifest = permission_manifest()
    if manifest is None or not path:
        return []
    keys = _switch_off_keys(manifest, path, value)
    await _clear_incident_keys(guild, keys)
    return keys


async def clear_setting_change_incidents(guild: discord.Guild, setting: str, before, after) -> list:
    """A CHANGED role or channel setting closes its features' incidents (2026-12-21,
    owner rulings; channels by ruling R2): ``Manifest.incidents_cleared_by_setting
    (setting)``, each feature whose ``RoleNeed`` or ``ChannelNeed`` reads it plus each
    naming it in ``cleared_by``. ``before`` / ``after`` are compared as sets of ids, so
    a reorder or the same id as text and as a number is no change. Nothing without a
    manifest. Call only after the save went through. Returns the keys; never raises."""
    manifest = permission_manifest()
    core = permission_core()
    if manifest is None or core is None or not setting:
        return []
    try:
        if not core.ids_changed(before, after, manifest.ids_mode(setting)):
            return []
        keys = list(manifest.incidents_cleared_by_setting(setting))
    except Exception:
        logger.warning("Could not read the features of setting %s", setting, exc_info=True)
        return []
    await _clear_incident_keys(guild, keys)
    return keys


async def clear_node_incident(node: PanelNode, guild: discord.Guild, parent: Optional[PanelNode] = None) -> None:
    """Switching ``node``'s feature off through the panel (its toggle) closes the
    incidents of every feature that switch turns off (2026-12-21,
    ``Manifest.incidents_cleared_by_switch`` over the toggle's switch,
    ``_toggle_switch``): the node's own feature, and any other feature switched by the
    same path that does not ``keep_incident_when_off``. A feature with no switch closes
    only its own. A menu without ``permission_feature`` whose toggle sets its own
    ``permission_switch`` (round E3, 2026-12-22) closes those of every feature that switch
    turned off, as its option did. A no-op for a node without either field."""
    key = node_feature(node, parent)
    if key is None:
        path = switch_path(node) if node.kind == "menu" else None
        if path is not None:
            await clear_switch_off_incidents(guild, path, False)
        return
    manifest = permission_manifest()
    keys = [key]
    try:
        switch = _toggle_switch(manifest.feature(key), node)
    except Exception:
        logger.warning("Could not read the switch of %s", key, exc_info=True)
        switch = None
    if switch is not None:
        keys = _switch_off_keys(manifest, switch.path, False, fallback=key)
    await _clear_incident_keys(guild, keys)


def _incident_target(incident: Mapping) -> Optional[str]:
    """The target of an incident record (2026-12-21), or None for a feature's one
    record."""
    raw = incident.get("target")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _target_object(guild: discord.Guild, target: str) -> tuple[Optional[str], Any]:
    """``("role", role)``, else ``("channel", channel)``, for what ``target`` names in
    this server, or ``(None, None)``. Never raises (a failed read is ``(None, None)``,
    and ``_target_gone`` then says "cannot tell")."""
    tid = _as_id(target)
    if tid is None:
        return None, None
    try:
        role = guild.get_role(tid)
        if role is not None:
            return "role", role
        getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
        channel = getter(tid) if getter is not None else None
    except Exception:
        return "unreadable", None
    return ("channel", channel) if channel is not None else (None, None)


def _target_gone(guild: discord.Guild, target: str) -> bool:
    """True when this server is readable and has neither a role nor a channel ``target``
    (deleted since the record was written). False when that cannot be told."""
    if getattr(guild, "unavailable", False) or _as_id(target) is None:
        return False
    return _target_object(guild, target)[0] is None


def _target_label(guild: discord.Guild, target: str) -> str:
    """How a panel names an incident's target: a role as **@name** (the verdict texts'
    form, never a mention, so nothing pings), a channel as its mention, else its id."""
    kind, found = _target_object(guild, target)
    if kind == "role":
        return f"**@{_typed(str(getattr(found, 'name', '')))}**"
    if kind == "channel":
        return f"<#{target}>"
    return f"the role or channel `{target}`"


def _custom_targets(feature) -> bool:
    """True when ``feature``'s targets are the bot's own things, not roles or channels
    (``Feature.target_kind`` "custom", 2026-12-29)."""
    return bool(getattr(feature, "per_target", False)) and getattr(feature, "target_kind", None) == "custom"


def _failed_elsewhere(guild: discord.Guild, incident: Mapping) -> bool:
    """True when the record is about ANOTHER server's permissions (``failed_in``,
    2026-12-29: a call made there on this server's behalf). Nothing read from this server
    can judge it, close it or offer a grant for it."""
    origin = str(incident.get("failed_in") or "").strip()
    return bool(origin) and origin != str(guild.id)


def _record_target_gone(guild: discord.Guild, feature, incident: Mapping, target: str) -> bool:
    """``_target_gone`` for a record whose target this server can look up: never for the
    bot's own things (``_custom_targets``) or a failure in another server, whose roles and
    channels are not this server's."""
    if _custom_targets(feature) or _failed_elsewhere(guild, incident):
        return False
    return _target_gone(guild, target)


#: The longest name a bot-supplied target name is drawn with.
_MAX_TARGET_NAME = 100


async def _custom_target_names(guild: discord.Guild, targets) -> dict:
    """The names of the bot's own targets (``_custom_targets``) as panel text, from the
    optional ``PERMISSION_TARGET_NAMES`` binding (async ``(guild_id, targets) ->
    {target: name}``, 2026-12-29): on one line, at most ``_MAX_TARGET_NAME`` characters,
    markdown escaped (a member may have typed it). Only the targets it named. Empty with no
    targets, without the binding or on any failure (logged)."""
    wanted = list(dict.fromkeys(t for t in targets if t))
    reader = _seam_binding("PERMISSION_TARGET_NAMES")
    if not wanted or not callable(reader):
        return {}
    try:
        found = await reader(guild.id, wanted)
        named = {str(k).strip(): " ".join(v.split()) for k, v in dict(found or {}).items()
                 if isinstance(v, str)}
    except Exception:
        logger.warning("PERMISSION_TARGET_NAMES failed in guild %s", guild.id, exc_info=True)
        return {}
    return {t: _typed(_short_name(named[t])) for t in wanted if named.get(t)}


def _typed(name: str) -> str:
    """A name members can write, as it was typed: no bold, no mention and no link hidden
    behind words. ``escape_markdown`` leaves a second ``[words](address)`` as a link."""
    return re.sub(r"([\\_*~|`\[<])", r"\\\1", name)


def _short_name(name: str) -> str:
    return name if len(name) <= _MAX_TARGET_NAME else name[:_MAX_TARGET_NAME - 3] + "..."


async def _incident_target_names(guild: discord.Guild, feature, incidents) -> dict:
    """``_custom_target_names`` of the records of one feature, asked once; empty, with
    nothing asked, for a feature whose targets are roles or channels."""
    if not _custom_targets(feature):
        return {}
    return await _custom_target_names(guild, [_incident_target(doc) for doc in incidents])


def _incident_target_label(guild: discord.Guild, feature, target: str, names: Mapping) -> str:
    """``_target_label``, or for the bot's own things (2026-12-29) the name the bot gave
    (``_custom_target_names``) in bold, else "the item `id`"."""
    if not _custom_targets(feature):
        return _target_label(guild, target)
    name = names.get(target)
    return f"**{name}**" if name else f"the item `{target}`"


async def _current_targets(guild: discord.Guild, feature_key: str) -> Optional[set]:
    """The targets ``feature_key`` can still act on in this server, from the bot's
    optional ``PERMISSION_TARGETS`` binding (async ``(guild_id, feature_key) ->
    iterable of ids | None``, 2026-12-21), as text; None without the binding, when it
    answers None (cannot tell), or on any failure (logged)."""
    reader = _seam_binding("PERMISSION_TARGETS")
    if not callable(reader):
        return None
    try:
        found = await reader(guild.id, feature_key)
    except Exception:
        logger.warning("PERMISSION_TARGETS failed for %s in guild %s", feature_key, guild.id, exc_info=True)
        return None
    if found is None:
        return None
    try:
        return {str(t).strip() for t in found if t is not None and str(t).strip()}
    except Exception:
        logger.warning("PERMISSION_TARGETS answered something unreadable for %s", feature_key, exc_info=True)
        return None


async def _feature_incidents(guild: discord.Guild, feature, key: str, open_docs: list) -> list:
    """The open incident records of ``key`` to draw, in record order.

    A feature without ``per_target``: its first record or nothing, exactly as before.
    A ``per_target`` feature (2026-12-21): every record of it, each target on its own,
    after closing each target record whose target is gone (``_target_gone``: a role or
    channel deleted since) or that the bot no longer acts on (not among
    ``PERMISSION_TARGETS``, when the bot provides it: a role button taken out of the
    uploaded content). Nothing would ever close those records otherwise: nobody can
    press a button for a role that is not offered. Only ``PERMISSION_TARGETS`` closes a
    record whose targets are the bot's own things, or one about another server
    (``_record_target_gone``, 2026-12-29)."""
    if not getattr(feature, "per_target", False):
        first = next((doc for doc in open_docs if doc.get("feature") == key), None)
        return [first] if first is not None else []
    docs = [doc for doc in open_docs if doc.get("feature") == key]
    if not any(_incident_target(doc) is not None for doc in docs):
        return docs
    current = await _current_targets(guild, key)
    kept: list = []
    for doc in docs:
        target = _incident_target(doc)
        if target is not None and (_record_target_gone(guild, feature, doc, target)
                                   or (current is not None and target not in current)):
            await clear_feature_incident(guild, key, target=target)
            continue
        kept.append(doc)
    return kept


def _lacking_now(core, facts, names) -> Optional[list]:
    """The permission names the bot lacks server-wide NOW, in order, or None when
    its server permissions cannot be read."""
    try:
        server = facts.server_perms()
    except Exception:
        return None
    if server is None:
        return None
    return [n for n in dict.fromkeys(names) if core.is_known(n) and not core.has(server, n)]


def _permission_retry(feature_key: str):
    """The bot's retry for ``feature_key`` from the optional ``PERMISSION_RETRIES``
    binding (2026-12-21, owner ruling R3): a mapping of feature key to an async
    ``(guild) -> bool`` that makes the failed action again and answers True only when
    it all worked. None without the binding, without an entry, or on anything
    unreadable."""
    table = _seam_binding("PERMISSION_RETRIES")
    if not table:
        return None
    try:
        retry = table.get(feature_key)
    except Exception:
        logger.warning("PERMISSION_RETRIES is unreadable", exc_info=True)
        return None
    return retry if callable(retry) else None


async def _recheck_closes(feature_key: str, feature, guild: discord.Guild, target) -> bool:
    """A page re-check found what the incident names granted again: close it, or not
    (2026-12-21, owner ruling R3). A feature with a retry closes only when the retry
    answers True (a retry that raises or answers anything else keeps it open, logged);
    a feature with ``recheck_closes=False`` (a one-shot action nothing runs again on its
    own) stays open until the runtime succeeds; any other closes, as before. True when
    the incident was closed."""
    retry = _permission_retry(feature_key)
    if retry is not None:
        try:
            worked = await retry(guild)
        except Exception:
            logger.warning("The %s retry failed in guild %s", feature_key, guild.id, exc_info=True)
            worked = False
        if worked is not True:
            return False
    elif getattr(feature, "recheck_closes", True) is False:
        return False
    await clear_feature_incident(guild, feature_key, target=target)
    return True


async def _incident_block(state: _FeatureState, feature, incident: Mapping, verdict,
                          guild: discord.Guild, client_id, *,
                          shown=None, target_names: Optional[Mapping] = None,
                          ) -> Optional[tuple[str, Optional[str]]]:
    """The notice block for an open incident, or None when it is closed now.

    The recheck rule: when the feature's needs are all met (``verdict.ok``) AND the
    bot now holds every permission the incident names server-wide AND the incident
    was a server-wide failure (``server_scope`` True, 2026-12-21, owner ruling), it
    is closed here. Any other incident is never closed by a recheck, only by the
    runtime succeeding again: one that names nothing (a role above the bot: no
    permission fixes it), and one refused in a channel (an overwrite), which the
    bot's server-wide permissions cannot judge. A record without ``server_scope``
    reads as not server-wide. An incident whose text the page note already shows
    (``shown``, the verdict the page note was drawn from; ``verdict`` when not
    given) is not repeated.

    A target's record (a ``per_target`` feature, 2026-12-21) is re-checked and closed
    on its own by the same rule, and its block names the target
    (``_target_label``).

    When the recheck rule holds (2026-12-21, owner ruling R3): a feature with a retry
    (``PERMISSION_RETRIES``) has the failed action made again first and is closed only
    when the retry says it worked; a feature declaring ``recheck_closes=False`` is never
    closed here (only the runtime succeeding closes it); any other is closed as before.
    Not closed, the block is drawn as usual.

    A record about another server (``_failed_elsewhere``, 2026-12-29) is never re-checked,
    never retried, offers no grant link (this server's would be the wrong one), and is
    drawn even when this server's own note says the same words: its text names the server
    it is about. ``target_names``: ``_custom_target_names`` of the page's records."""
    target = _incident_target(incident) if getattr(feature, "per_target", False) else None
    names = _missing_names(incident)
    elsewhere = _failed_elsewhere(guild, incident)
    lacking = None if elsewhere else _lacking_now(state.core, state.facts, names)
    if (not elsewhere and verdict.ok and names and lacking == []
            and incident.get("server_scope") is True):
        if await _recheck_closes(state.key, feature, guild, target):
            return None
    text = str(incident.get("text") or "").strip()
    shown_problems = (shown if shown is not None else verdict).problems
    if text and not elsewhere and text in {p.text for p in shown_problems}:
        return None
    label = getattr(feature, "label", "") or state.key
    if target is not None:
        aimed = _incident_target_label(guild, feature, target, target_names or {})
        body = f"**{label}** stopped working for {aimed} the last time it ran."
    else:
        body = f"**{label}** stopped working the last time it ran."
    if text:
        body = f"{body}\n\n{text}"
    url = _incident_link(state, guild, client_id, lacking)
    if url:
        body = with_grant_sentence(body)
    return f"**{FEATURE_INCIDENT_TITLE}**\n\n{body}", url


#: How much of one page the blocks of per-target records may take (2026-12-29). Discord
#: refuses a message over 4000 characters or 40 components, and one lost permission can
#: fail every rule of a server at once; the page must still open then.
_MAX_TARGET_BLOCKS = 3
_MAX_TARGET_BLOCK_CHARS = 1800
#: How many targets a line names before "and N more".
_MAX_NAMED_TARGETS = 5


def _name_list(names: list) -> str:
    """``A, B``, or the first ``_MAX_NAMED_TARGETS`` and how many more there are."""
    if len(names) <= _MAX_NAMED_TARGETS:
        return ", ".join(names)
    return f"{', '.join(names[:_MAX_NAMED_TARGETS])} and {len(names) - _MAX_NAMED_TARGETS} more"


class _TargetRoom:
    """The room left on one page for the blocks of per-target records (2026-12-29)."""

    def __init__(self) -> None:
        self.blocks = _MAX_TARGET_BLOCKS
        self.chars = _MAX_TARGET_BLOCK_CHARS

    def take(self, text: str, *, first: bool = False) -> bool:
        """True when a block may be drawn. A feature's ``first`` always is, so no feature
        on the page is left without a reason."""
        if not first and (self.blocks <= 0 or len(text) > self.chars):
            return False
        self.blocks -= 1
        self.chars -= len(text)
        return True


async def _incident_blocks(state: _FeatureState, feature, incidents: list, verdict,
                           guild: discord.Guild, client_id, room: _TargetRoom, *,
                           shown=None) -> list[tuple[str, Optional[str]]]:
    """``_incident_block`` of each of ``feature``'s records, in their order.

    Every record is re-checked as always, but only as many target blocks as fit the page
    (``room``) are drawn: first those whose reason is not drawn yet, then those with a
    grant link. The rest are named together in one last block, whose link asks for what
    they still lack, so neither a failure nor its fix is lost."""
    names = await _incident_target_names(guild, feature, incidents)
    per_target = getattr(feature, "per_target", False)
    blocks: dict[int, tuple[str, Optional[str]]] = {}
    waiting: list[int] = []
    for at, incident in enumerate(incidents):
        block = await _incident_block(state, feature, incident, verdict, guild, client_id,
                                      shown=shown, target_names=names)
        if block is None:
            continue
        blocks[at] = block
        if per_target and _incident_target(incident) is not None:
            waiting.append(at)

    reasons: set[str] = set()
    first = True
    left_out: list[int] = []
    while waiting:
        at = min(waiting, key=lambda n: (_reason(incidents[n]) in reasons, blocks[n][1] is None, n))
        waiting.remove(at)
        if room.take(blocks[at][0], first=first):
            reasons.add(_reason(incidents[at]))
            first = False
        else:
            left_out.append(at)
    if not left_out:
        return list(blocks.values())

    left_out.sort()
    lacking: list[str] = []
    for at in left_out:
        if blocks.pop(at)[1] is not None:
            lacking += _lacking_now(state.core, state.facts, _missing_names(incidents[at])) or []
    labels = [_incident_target_label(guild, feature, _incident_target(incidents[at]), names)
              for at in left_out]
    body = (f"**{getattr(feature, 'label', '') or state.key}** also stopped working for "
            f"{_name_list(labels)}. Only some failures are explained on this page. One leaves "
            f"it when it works again, and another takes its place.")
    url = _incident_link(state, guild, client_id, list(dict.fromkeys(lacking)))
    if url:
        body = with_grant_sentence(body)
    return [*blocks.values(), (f"**{FEATURE_INCIDENT_TITLE}**\n\n{body}", url)]


def _reason(incident: Mapping) -> str:
    return str(incident.get("text") or "").strip()


def _missing_names(incident: Mapping) -> list[str]:
    return [n for n in incident.get("missing") or () if isinstance(n, str)]


def _incident_link(state: _FeatureState, guild: discord.Guild, client_id, lacking) -> Optional[str]:
    """The grant link for ``lacking``; None with nothing to grant or when it cannot be built."""
    if not client_id or not lacking:
        return None
    try:
        return state.core.grant_url(client_id, guild.id, _self_role_perms(state.facts), lacking)
    except Exception:
        logger.warning("Could not build a grant link", exc_info=True)
        return None


async def feature_page_note(
    cog, node: PanelNode, feature_key: str, guild: discord.Guild, toggle_state: Optional[bool],
) -> dict:
    """The ``build_menu_view`` keywords for a feature menu's page.

    While the feature is on: ``permission_warning`` (the core's problem text) with
    the grant sentence and ``permission_grant_url`` when something is missing
    server-wide, and ``permission_notices``: the warnings block, then the open
    incident's block (``_incident_block``). Off (its toggle, or its manifest
    switches): nothing, and an open incident is closed, since an off feature does
    not run, unless the feature ``keep_incident_when_off`` (2026-12-21; it then stays
    on the panel home's "Needs attention" line). A read that fails draws nothing, so
    a page is never lost to it:
    ``{"permission_warning": None}``, exactly what the older note returns.

    ``node.permission_incident_features`` adds, on or off, a block for each of
    those features' open incidents (``_related_incident_blocks``), after the
    page's own; switching off never closes them."""
    note: dict = {"permission_warning": None}
    state = await _feature_state(feature_key, guild)
    if state is None:
        return note
    client_id = cog_client_id(cog)
    try:
        feature = state.manifest.feature(feature_key)
        open_docs = await _open_incidents(guild)
        if toggle_state is False or not feature.is_on(state.values):
            # A feature that ``keep_incident_when_off`` (2026-12-21) keeps it: switching
            # off does not close it, so an off page does not either. A per-target
            # feature closes every target (``clear_feature_incident``).
            open_own = any(doc.get("feature") == feature_key for doc in open_docs)
            if open_own and not getattr(feature, "keep_incident_when_off", False):
                await clear_feature_incident(guild, feature_key)
            related = await _related_incident_blocks(node, feature_key, open_docs, guild,
                                                     client_id, shown=None)
            if related:
                note["permission_notices"] = related
            return note
        verdict = state.core.evaluate(state.manifest, feature_key, state.values, state.facts)
        notices: list[tuple[str, Optional[str]]] = []
        room = _TargetRoom()
        if not verdict.ok:
            text = verdict.text()
            url = _verdict_link(verdict, guild, client_id, state.facts)
            if url is None:
                note = {"permission_warning": text}
            else:
                note = {"permission_warning": with_grant_sentence(text), "permission_grant_url": url}
        if verdict.warnings:
            warnings_only = state.core.Verdict(problems=verdict.warnings)
            body = warnings_only.text()
            url = _verdict_link(warnings_only, guild, client_id, state.facts)
            if url:
                body = with_grant_sentence(body)
            notices.append((f"**{FEATURE_WARNINGS_TITLE}**\n\n{body}", url))
        incidents = await _feature_incidents(guild, feature, feature_key, open_docs)
        notices.extend(await _incident_blocks(state, feature, incidents, verdict, guild,
                                              client_id, room))
        notices.extend(await _related_incident_blocks(node, feature_key, open_docs, guild,
                                                      client_id, shown=verdict, room=room))
    except Exception:
        logger.exception("Permission note of %s failed in guild %s", feature_key, guild.id)
        return {"permission_warning": None}
    if notices:
        note["permission_notices"] = notices
    return note


async def related_incident_notices(cog, node: PanelNode,
                                   guild: discord.Guild) -> list[tuple[str, Optional[str]]]:
    """The ``permission_notices`` of a menu WITHOUT ``permission_feature`` that names
    ``permission_incident_features`` (2026-12-21, opt-in): only the blocks of those
    features' open incidents (``_related_incident_blocks``), each re-checked live and
    closed by the same rules as on a feature page. The menu's ``permission_warning``
    stays whatever the older note gives.

    Empty, with nothing read, for a menu with a ``permission_feature`` (its feature
    page draws them) or without the field. Empty without a manifest,
    ``PERMISSION_VALUES``, the core or an incident store, and on any failure (logged),
    so a page is never lost to it."""
    if getattr(node, "permission_feature", None):
        return []
    if not (getattr(node, "permission_incident_features", ()) or ()):
        return []
    if permission_manifest() is None or _seam_binding("PERMISSION_VALUES") is None or permission_core() is None:
        return []
    try:
        open_docs = await _open_incidents(guild)
        return await _related_incident_blocks(node, None, open_docs, guild,
                                              cog_client_id(cog), shown=None)
    except Exception:
        logger.exception("Permission incidents of menu %s failed in guild %s",
                         getattr(node, "key", "?"), guild.id)
        return []


async def _related_incident_blocks(node: PanelNode, feature_key: Optional[str], open_docs: list,
                                   guild: discord.Guild, client_id, *, shown,
                                   room: Optional[_TargetRoom] = None) -> list[tuple[str, Optional[str]]]:
    """The blocks of the open incidents of ``node.permission_incident_features``
    (empty by default), in that order, each by ``_incident_block`` under its own
    feature's label. ``feature_key`` is the page's own feature (skipped in the
    list), None on a menu without one (``related_incident_notices``).

    The recheck reads each feature as if its own switches were on (its needs on
    its stored settings, as a picker save does), because it is shown while the
    page's feature is off too: an off feature's empty verdict must not close an
    incident whose channel is still blocked. A text the page note already shows
    (``shown``) is not repeated. A feature the manifest lacks, or a read that
    fails, is logged and skipped; the other blocks still come."""
    blocks: list[tuple[str, Optional[str]]] = []
    room = room or _TargetRoom()
    manifest = permission_manifest()
    for key in dict.fromkeys(getattr(node, "permission_incident_features", ()) or ()):
        if key == feature_key:
            continue
        if manifest is None or key not in manifest.features:
            logger.error(
                "Panel node %s names permission incident feature %r, which the manifest does not declare",
                getattr(node, "key", "?"), key,
            )
            continue
        if not any(doc.get("feature") == key for doc in open_docs):
            continue
        try:
            state = await _feature_state(key, guild)
            if state is None:
                continue
            related = state.manifest.feature(key)
            forced = dict(state.values)
            for switch in related.when:
                if not switch.is_on(forced.get(switch.path)):
                    forced[switch.path] = switch.on[0]
            verdict = state.core.evaluate(state.manifest, key, forced, state.facts)
            # A per-target feature's targets each get their own block (2026-12-21), as many
            # as fit the page (2026-12-29); any other feature has one record.
            incidents = await _feature_incidents(guild, related, key, open_docs)
            blocks.extend(await _incident_blocks(
                state, related, incidents, verdict, guild, client_id, room,
                shown=shown if shown is not None else state.core.Verdict()))
        except Exception:
            logger.exception("Permission incident of %s failed in guild %s", key, guild.id)
            continue
    return blocks


async def needs_attention_text(guild: discord.Guild) -> Optional[str]:
    """The panel home's "Needs attention" line: every feature of this server with
    an open runtime incident, by its manifest label (its key when the manifest no
    longer has it). None without incidents, a manifest or an incident store, and
    on any failure. A feature's page closes an incident that is resolved.

    A ``per_target`` feature (2026-12-21) names its open targets after its label (the
    first ``_MAX_NAMED_TARGETS``, then how many more),
    ``**Info Board** (**@Members**, **@Gamers**)``; a target whose role or channel is
    gone is left out (its page closes it). Every other feature reads as before. Targets
    that are the bot's own things (2026-12-29) are named by ``PERMISSION_TARGET_NAMES``,
    and one ``PERMISSION_TARGETS`` no longer names is left out the same way."""
    if _seam_binding("PERMISSION_INCIDENTS") is None:
        return None
    manifest = permission_manifest()
    if manifest is None:
        return None
    labels: list[str] = []
    targets: dict[str, list[str]] = {}
    try:
        docs = await _open_incidents(guild)
        custom = [doc for doc in docs if _incident_target(doc) is not None
                  and _custom_targets(manifest.features.get(str(doc.get("feature"))))]
        names = await _custom_target_names(guild, [_incident_target(doc) for doc in custom])
        current = {key: await _current_targets(guild, key)
                   for key in dict.fromkeys(str(doc.get("feature")) for doc in custom)}
        for doc in docs:
            key = str(doc.get("feature"))
            feature = manifest.features.get(key)
            label = getattr(feature, "label", "") or key
            target = _incident_target(doc) if getattr(feature, "per_target", False) else None
            if target is None:
                labels.append(label)
                continue
            if _record_target_gone(guild, feature, doc, target):
                continue
            if current.get(key) is not None and target not in current[key]:
                continue
            labels.append(label)
            targets.setdefault(label, [])
            named = _incident_target_label(guild, feature, target, names)
            if named not in targets[label]:
                targets[label].append(named)
    except Exception:
        logger.warning("Could not list the features needing attention", exc_info=True)
        return None
    labels = list(dict.fromkeys(label for label in labels if label))
    if not labels:
        return None

    def _entry(label: str) -> str:
        named = targets.get(label)
        if not named:
            return f"**{label}**"
        return f"**{label}** ({_name_list(named)})"

    names = ", ".join(_entry(label) for label in labels)
    where = "Open it below" if len(labels) == 1 else "Open each one below"
    return (
        f"**Needs attention:** {names} stopped working for a missing permission. "
        f"{where} to see what the bot needs."
    )


# -- Saves -------------------------------------------------------------------

def _picked_value(manifest, feature_key: str, setting: str, values: list):
    """The picked values as the manifest reads the stored value at ``setting``: a
    list of ids (``value`` / ``keys``), or a dict of them (``values``).

    The shape comes from the first need declaring ``setting``, searched in
    ``feature_key``'s chain first, then in every other feature, because a setting
    may be read only by another feature (``evaluate_setting`` checks those too)."""
    chain = manifest.chain(feature_key)
    others = [f for k, f in manifest.features.items() if all(f is not c for c in chain)]
    mode = "value"
    found = False
    for feature in (*chain, *others):
        for need in (*feature.channels, *feature.roles):
            if need.setting == setting:
                mode = need.ids
                found = True
                break
        if found:
            break
    picked = [str(v) for v in values]
    if mode == "values":
        return {str(i): v for i, v in enumerate(picked)}
    return picked


#: Title of a refused save to an access-role setting (a ``grant_access`` need): the
#: one ``panel_roles_pair``'s validator has always used ("Invalid Selection").
ACCESS_ROLE_SAVE_TITLE = "Invalid Selection"


def _is_access_setting(manifest, setting: str) -> bool:
    """True when ``setting`` is read as a ``grant_access`` role need anywhere in the
    manifest (who may open something), not a role the bot hands out."""
    return any(
        need.setting == setting and need.use == "grant_access"
        for feature in manifest.features.values() for need in feature.roles
    )


async def feature_save_refusal(
    cog, node: PanelNode, feature_key: str, guild: discord.Guild, values: list, *,
    title: Optional[str] = None, lead: Optional[str] = None,
) -> Optional[discord.ui.LayoutView]:
    """The refusal for saving ``values`` to ``node`` (a picker naming its
    ``permission_setting``), or None to let the save through.

    - A save to one of the feature's own switches is the switch-on check
      (``evaluate_switch_on``: only off to on, the whole feature): "Cannot Enable".
    - Any other save is the core's ``evaluate_setting`` with the picked values
      laid over the stored ones, keeping only the problems of THIS setting, so an
      unrelated save is never refused for an old problem elsewhere: "Permission
      Issue". The node's own feature is checked as if switched on, so an
      unusable pick is refused at once whatever its switch says (as a picker's
      own declared permissions are); another feature reading the same setting
      adds its needs only while that feature is on (a conditional need, such as
      Manage Threads while Auto-Delete Threads is on). Warnings never refuse.

    A picked channel or role that no longer exists is refused with the older
    checks' words (``CHANNEL_GONE_TEXT`` / ``ROLE_GONE_TEXT``): the panel reads
    Discord's own cache (``evaluate_setting(..., refuse_missing=True)``). A pick of
    several items names EVERY item refused, each text once, in pick order.
    An access-role setting (a ``grant_access`` need, such as Panel Access Roles)
    is titled "Invalid Selection" (``ACCESS_ROLE_SAVE_TITLE``), the title its
    older validator used; its text is unchanged. A refusal a channel need words itself
    (``ChannelNeed.refusal``, 2026-12-21) is titled with its declared ``title``.

    An empty pick (a clear) is never refused. ``title`` replaces the title and
    ``lead`` goes before the text (the Create button's "Created but not saved").
    A read or check that fails refuses with the engine's failure notice."""
    if not values:
        return None
    setting = node.permission_setting
    if lead:
        failure = build_failure_notice_layout(
            title or "Failed to save", f"{lead} the bot's permissions could not be checked.",
        )
    else:
        failure = build_failure_notice_layout(title or "Failed to save", f"Could not save **{node.label}**.")
    state = await _feature_state(feature_key, guild, setting=setting)
    if state is None:
        return failure
    try:
        feature = state.manifest.feature(feature_key)
        picked = _picked_value(state.manifest, feature_key, setting, list(values))
        if setting in {switch.path for switch in feature.when}:
            verdict = state.core.evaluate_switch_on(
                state.manifest, feature_key, state.values, {setting: picked}, state.facts,
            )
            verdict = _with_required(state.core, state.manifest, verdict, state.values,
                                     {setting: picked})
            default_title = "Cannot Enable"
        else:
            merged = dict(state.values)
            merged[setting] = picked
            found = state.core.evaluate_setting(
                state.manifest, setting, merged, state.facts, feature_key=feature_key,
                refuse_missing=True,
            )
            verdict = state.core.Verdict(problems=found.problems)
            default_title = (
                ACCESS_ROLE_SAVE_TITLE if _is_access_setting(state.manifest, setting)
                else "Permission Issue"
            )
            # A need's own words carry their own title (``Refusal.title``, 2026-12-21).
            declared = {getattr(p, "title", None) for p in verdict.problems}
            if len(declared) == 1 and None not in declared:
                default_title = declared.pop()
    except Exception:
        logger.exception("Permission check of %s failed in guild %s", feature_key, guild.id)
        return failure
    if verdict.ok:
        return None
    return verdict_notice(
        title or default_title, verdict, guild, cog_client_id(cog), facts=state.facts, lead=lead,
    )


#: The guard calls whose second argument is the feature key a call site records or clears.
SITE_GUARD_CALLS = frozenset({"guarded", "run_guarded", "clear_incident", "note_refusal"})


def features_shown_by_pages(root: PanelNode, *, also: Optional[Callable] = None) -> set:
    """Every feature whose open incident some menu page of the panel tree under ``root``
    draws (2026-12-21, B3): a menu's ``permission_feature`` and its
    ``permission_incident_features``. ``also(node)`` may return one more node (or None)
    to walk for a page reached outside ``children`` (TheCodex's Embed Settings section
    menus). For a bot's test: every feature a guarded call records must be in here, or
    the home's "Needs attention" line sends the admin to a page that shows nothing."""
    shown: set = set()
    seen: set = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if getattr(node, "kind", None) == "menu":
            if node.permission_feature:
                shown.add(node.permission_feature)
            shown.update(node.permission_incident_features or ())
        stack.extend((node.children or {}).values())
        if also is not None:
            stack.append(also(node))
    return shown


def features_named_by_sites(sources: Iterable[str], *, variable_ok: int = 0) -> set:
    """Every feature key the Python ``sources`` pass to the guard (``SITE_GUARD_CALLS``:
    ``guarded`` and ``clear_incident`` / ``note_refusal`` second argument, ``run_guarded``
    fourth), for a bot's test that every recorded feature is declared and shown by a page
    (2026-12-21, B3). A key that is not a constant string raises ``ValueError`` naming
    the line, so a test cannot pass by missing it, unless the caller allows exactly
    ``variable_ok`` such sites (a helper handed its key, such as TheHost's counting role
    reset; the caller then pins the keys handed to it). A different count raises too."""
    import ast

    named: set = set()
    variable: list = []
    for source in sources:
        for call in ast.walk(ast.parse(source)):
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name not in SITE_GUARD_CALLS:
                continue
            index = 3 if name == "run_guarded" else 1
            key = call.args[index] if len(call.args) > index else None
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                variable.append(f"line {call.lineno}: {name} names no constant feature key")
                continue
            named.add(key.value)
    if len(variable) != variable_ok:
        raise ValueError("; ".join(variable) or f"expected {variable_ok} variable keys, found none")
    return named


async def feature_after_save(
    node: PanelNode, guild: discord.Guild, values: list, parent: Optional[PanelNode] = None,
    *, before=None,
) -> None:
    """After a picker save that went through (a node naming its ``permission_setting``):

    - a save that switched the feature OFF (an on/off option naming one of its switches)
      closes the incidents of every feature that switch turns off, except those that
      ``keep_incident_when_off`` (``clear_switch_off_incidents``; the node's own feature
      among them);
    - ``before`` given (2026-12-21, the stored value before the save): a CHANGED role
      or channel setting closes the incidents of its features
      (``clear_setting_change_incidents``; channels by owner ruling R2). A setting no
      ``RoleNeed`` or ``ChannelNeed`` reads and no feature names in ``cleared_by``
      closes nothing.

    A no-op for a node without the field."""
    key = save_feature(node, parent)
    if key is None:
        return
    setting = node.permission_setting
    try:
        feature = permission_manifest().feature(key)
        switch = next((s for s in feature.when if s.path == setting), None)
    except Exception:
        logger.warning("Could not read the switch of %s", key, exc_info=True)
        return
    if switch is not None:
        if not switch.is_on(list(values or [])):
            keys = _switch_off_keys(permission_manifest(), setting, list(values or []), fallback=key)
            await _clear_incident_keys(guild, keys)
        return
    if before is not None:
        await clear_setting_change_incidents(guild, setting, list(before), list(values or []))


async def feature_after_clear(
    node: PanelNode, guild: discord.Guild, before: list, parent: Optional[PanelNode] = None,
) -> None:
    """After a picker's Clear went through (2026-12-21): unsetting a stored role or
    channel is a change, so its features' incidents close
    (``clear_setting_change_incidents``). A no-op for a node without
    ``permission_setting`` and for a setting no role or channel need reads."""
    if save_feature(node, parent) is None:
        return
    await clear_setting_change_incidents(guild, node.permission_setting, list(before or []), [])


# -- A Clear that switches a feature off (2026-12-21) -----------------------

#: The title of the notice after a picker's Clear also switched a feature off.
REQUIRED_CLEARED_TITLE = "Switched Off"

#: What the admin is told when the switch a Clear should have turned off could not be
#: (no on/off option for it in the panel, or its save failed). ``{feature}`` and
#: ``{label}`` in bold, as ``REQUIRED_CLEARED_TEXT``.
REQUIRED_CLEAR_FAILED_TEXT = (
    "Clearing the {label} left {feature} on, and it could not be switched off. "
    "Switch it off yourself: it cannot run without a {label}."
)


@dataclass(frozen=True)
class ClearSwitchOff:
    """One switch a Clear turned off (``required_clear_switch_offs``): the on/off option
    written (``node``, None when the panel has none for ``path``), its menu, its values
    before and after, whether the write went through, and the admin's notice text."""

    path: str
    node: Optional[PanelNode]
    parent: Optional[PanelNode]
    before: list
    after: list
    ok: bool
    text: str


def _switch_writer(root: Optional[PanelNode], path: str, switch) -> tuple:
    """The on/off option that saves the switch at ``path``, its menu and the option
    value that leaves the switch off: the first node in ``root``'s tree, depth first,
    whose ``permission_switch`` is ``path`` (else whose ``permission_setting`` is), that
    has ``set_values`` and an option ``switch`` reads as off. ``(None, None, None)``
    when there is none."""
    if root is None:
        return None, None, None
    found: dict = {}

    def walk(node: PanelNode, parent: Optional[PanelNode]) -> None:
        for child in (getattr(node, "children", None) or {}).values():
            if not isinstance(child, PanelNode):
                continue
            names = (getattr(child, "permission_switch", None), getattr(child, "permission_setting", None))
            if path in names and getattr(child, "set_values", None) and getattr(child, "options", None):
                off = next((value for value, *_rest in child.options if not switch.is_on([value])), None)
                if off is not None:
                    rank = 0 if names[0] == path else 1
                    found.setdefault(rank, (child, parent, off))
            walk(child, child)

    walk(root, None)
    for rank in (0, 1):
        if rank in found:
            return found[rank]
    return None, None, None


async def required_clear_switch_offs(
    node: PanelNode, guild: discord.Guild, before: list, parent: Optional[PanelNode] = None,
    *, root: Optional[PanelNode] = None,
) -> list:
    """After a picker's Clear went through (2026-12-21, owner ruling "clear it and turn
    the system off"): every switch the manifest says the cleared setting's absence turns
    off (a ``Required(clear_turns_off=True)`` on ``node.permission_setting``, the core's
    ``required_clears``: the setting held an id before the Clear and the switch is on)
    is switched off through the panel's own on/off option for it (``_switch_writer`` over
    ``root``), and the incidents of the features it switched off close, as for any switch
    saved off (``clear_switch_off_incidents``).

    ``before`` is the picker's stored values before the Clear. Returns one
    ``ClearSwitchOff`` per switch (its notice text in bold), for the caller's audit and
    notice. Empty, with nothing read, for a node without ``permission_setting`` and for a
    setting no ``Required(clear_turns_off=True)`` names, which is every bot that has not
    declared one. Never raises."""
    key = save_feature(node, parent)
    if key is None:
        return []
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    if getattr(core, "required_clears", None) is None or manifest is None or reader is None:
        return []
    setting = node.permission_setting
    try:
        paths = core.required_clear_settings(manifest, setting)
        if paths == [setting]:
            return []
        stored = dict(await reader(guild.id, paths) or {})
        old = dict(stored)
        old[setting] = _picked_value(manifest, key, setting, list(before or []))
        clears = core.required_clears(manifest, old, {setting: []})
    except Exception:
        logger.exception("Could not read what clearing %s switches off in guild %s", setting, guild.id)
        return []
    results: list = []
    for cleared in clears:
        for path in cleared.switches:
            writer, menu, off = _switch_writer(root, path, manifest.path_switch(path))
            ok = False
            old_vals: list = []
            if writer is None:
                logger.error("No on/off option in the panel saves switch %s; it stays on", path)
            else:
                try:
                    old_vals = list(await writer.get_values(guild.id)) if writer.get_values else []
                    ok = bool(await writer.set_values(guild.id, [off]))
                except Exception:
                    logger.exception("Could not switch %s off in guild %s", path, guild.id)
                    ok = False
            if ok:
                await clear_switch_off_incidents(guild, path, [off])
                text = cleared.text(bold=True)
            else:
                text = REQUIRED_CLEAR_FAILED_TEXT.format(
                    feature=f"**{cleared.feature_label}**", label=f"**{cleared.label}**")
            results.append(ClearSwitchOff(path, writer, menu, old_vals, [off] if ok else old_vals,
                                          ok, text))
    return results


def required_clear_notice(switched: list) -> Optional[discord.ui.LayoutView]:
    """The notice for what ``required_clear_switch_offs`` did, each text once, or None
    when it did nothing."""
    texts = list(dict.fromkeys(item.text for item in switched or ()))
    if not texts:
        return None
    return build_notice_layout(REQUIRED_CLEARED_TITLE, "\n\n".join(texts))


# -- One switch that starts several features (2026-12-21) -------------------

def switch_path(node: PanelNode) -> Optional[str]:
    """The manifest switch path an on/off option saves (``PanelNode.permission_switch``),
    or None when the node has none or the bot has no manifest, ``PERMISSION_VALUES`` or
    the core (nothing is read then)."""
    path = getattr(node, "permission_switch", None)
    if not path:
        return None
    if permission_manifest() is None or _seam_binding("PERMISSION_VALUES") is None or permission_core() is None:
        return None
    return path


async def switch_path_refusal(
    cog, node: PanelNode, guild: discord.Guild, values: list,
    failure: Optional[discord.ui.LayoutView] = None,
) -> Optional[discord.ui.LayoutView]:
    """The "Cannot Enable" notice for saving ``values`` to an on/off option with
    ``permission_switch``, or None to let it through.

    The core's ``evaluate_switch_path_on``: only off to on, against what is stored; every
    feature the switch starts (``Manifest.switch_check_features``) is checked with the
    switch on. A feature whose OWN switch this is (a sub-switch such as Auto-Kick New
    Accounts) is judged with its earlier switches on too, so it is refused for its own
    needs even while its master is off, exactly as its readiness note says before the
    press (round E3, 2026-12-22); any other feature keeps its other settings as stored,
    so one whose other switches are off needs nothing. The text of every problem once,
    and the Grant permissions link for
    what is missing server-wide. A read or check that fails refuses with the engine's
    failure notice ("Failed to save", or ``failure`` when given: a menu toggle's "Failed
    to update"), since the switch could not be checked."""
    path = switch_path(node)
    if path is None:
        return None
    if failure is None:
        failure = build_failure_notice_layout("Failed to save", f"Could not save **{node.label}**.")
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    try:
        facts = guild_facts(guild)
        if facts is None:
            return failure
        manifest.ensure_valid()
        stored = await reader(guild.id, core.switch_path_settings(manifest, path))
        verdict = core.evaluate_switch_path_on(manifest, path, dict(stored or {}), list(values or []), facts)
        verdict = _with_required(core, manifest, verdict, dict(stored or {}),
                                 {path: list(values or [])})
    except Exception:
        logger.exception("Permission check of switch %s failed in guild %s", path, guild.id)
        return failure
    if verdict.ok:
        return None
    return verdict_notice("Cannot Enable", verdict, guild, cog_client_id(cog), facts=facts)


async def switch_path_after_save(node: PanelNode, guild: discord.Guild, values: list) -> None:
    """After a save to an on/off option with ``permission_switch`` went through: saved
    off, the incidents of every feature it switched off close
    (``clear_switch_off_incidents``). Never raises."""
    path = switch_path(node)
    if path is not None:
        await clear_switch_off_incidents(guild, path, list(values or []))


# -- Round E3: a menu toggle and the lock over its switch (2026-12-22) -------

def menu_toggle_path(node: PanelNode) -> Optional[str]:
    """The manifest switch a menu's Enable / Disable sets: its ``permission_feature``'s
    toggle switch (``_toggle_switch``), else (round E3, 2026-12-22, opt-in) its own
    ``permission_switch``, for a menu whose switch starts several features and is none of
    them (TheCodex's New Members Processing). None without either, or without the bot's
    manifest, ``PERMISSION_VALUES`` or the core. Never raises."""
    try:
        key = node_feature(node)
        if key is not None:
            switch = _toggle_switch(permission_manifest().feature(key), node)
            return switch.path if switch is not None else None
        return switch_path(node)
    except Exception:
        logger.warning("Could not read the switch of menu %s", getattr(node, "key", "?"), exc_info=True)
        return None


async def toggle_lock_text(node: PanelNode, guild_id: int, *, fail_closed: bool = False) -> Optional[str]:
    """The lock text when a ``SettingsLock`` covers the switch ``node``'s toggle sets
    (``menu_toggle_path``: a sub-switch drawn as a sub-menu's Enable button) and that
    lock's master switch is off, else None (round E3, 2026-12-22, owner rule "to edit a
    feature's settings, that feature needs to be on first", the panel agreeing with the
    dashboard's save). Switching it OFF is never refused (``toggle_lock_refusal`` asks
    only for a switch going on). A master switch that cannot be read answers None, or
    the lock text with ``fail_closed``. Nothing is read for a manifest without a lock
    over that switch."""
    path = menu_toggle_path(node)
    if path is None:
        return None
    manifest = permission_manifest()
    finder = getattr(manifest, "lock_for", None) if manifest is not None else None
    lock = finder(path) if finder is not None else None
    if lock is None:
        return None
    on = await _switch_is_on(lock.switch, guild_id)
    if on is None:
        return lock.message(bold=True) if fail_closed else None
    return None if on else lock.message(bold=True)


async def toggle_lock_refusal(node: PanelNode, guild: discord.Guild) -> Optional[discord.ui.LayoutView]:
    """The "Setting Locked" notice for switching ``node``'s toggle ON while a lock covers
    its switch and the lock's master switch is off (``toggle_lock_text``, failing closed:
    an unreadable master refuses with the failure notice), else None."""
    path = menu_toggle_path(node)
    if path is None:
        return None
    manifest = permission_manifest()
    finder = getattr(manifest, "lock_for", None) if manifest is not None else None
    lock = finder(path) if finder is not None else None
    if lock is None:
        return None
    on = await _switch_is_on(lock.switch, guild.id)
    if on is None:
        return build_failure_notice_layout("Failed to update", f"Could not update **{node.label}**.")
    if on:
        return None
    return build_notice_layout(LOCKED_TITLE, lock.message(bold=True))


async def menu_switch_refusal(cog, node: PanelNode, guild: discord.Guild) -> Optional[discord.ui.LayoutView]:
    """The "Cannot Enable" notice for a toggled menu WITHOUT ``permission_feature`` whose
    Enable sets ``permission_switch`` (round E3, 2026-12-22): exactly the on/off option's
    judgement (``switch_path_refusal`` with the switch going on), so the button and the
    option it replaced refuse the same things. None for any other menu. A failed read
    refuses as every other toggle does ("Failed to update")."""
    if node_feature(node) is not None or switch_path(node) is None:
        return None
    failure = build_failure_notice_layout("Failed to update", f"Could not update **{node.label}**.")
    return await switch_path_refusal(cog, node, guild, [True], failure=failure)


# Every engine path that writes a value of a child a lock may cover calls
# ``lock_save_refusal`` (round E3, 2026-12-22); ``test_permission_round_e3_panel.py``
# parses ``admin_cog.py`` and fails on a writing function that does not.


# -- Round E1: readiness before the press, locks, pending notes (2026-12-22) --
#
# Owner rulings 2026-12-22: an ACTIVE panel that has already checked, before a switch is
# touched, whether the bot can honour it (the "Missing permissions" note with its Grant
# link, and the Enable button disabled); a feature's settings that cannot be changed while
# the feature is off; and a plain line for what a switched-on feature still waits for.
#
# Opt-in twice over, so a bot that does neither is unchanged:
#   - readiness and pending notes: ``PERMISSION_READINESS = True`` in the bot's
#     ``admin/settings/bindings.py`` (plus a manifest, ``PERMISSION_VALUES`` and the core);
#   - locks: a ``SettingsLock`` in the manifest AND ``PanelNode.permission_lock`` on the
#     menu whose children it locks.

#: The heading of the note for something a switched-on feature still waits for.
PENDING_TITLE = "Still to set up"
#: The lock notice's title (the engine's older lock notice uses the same one).
LOCKED_TITLE = "Setting Locked"
#: The dropdown description of a locked child: ``{label}`` is the lock's label.
LOCKED_OPTION_TEXT = "Locked - switch {label} on first"
#: The child kinds a lock never covers: navigation, and lists that only show.
_NEVER_LOCKED_KINDS = frozenset({"menu", "paginated_list"})


def readiness_enabled() -> bool:
    """True when the bot opted in with ``PERMISSION_READINESS = True`` and has a manifest,
    ``PERMISSION_VALUES`` and the core. Never raises."""
    if _seam_binding("PERMISSION_READINESS") is not True:
        return False
    return (permission_manifest() is not None and _seam_binding("PERMISSION_VALUES") is not None
            and permission_core() is not None)


async def switch_ready_verdict(path: str, guild: discord.Guild):
    """``(verdict, facts)``: the core's ``evaluate_switch_ready`` for the switch at ``path``
    in this server (the stored settings against Discord's facts) and the facts it read, or
    None when the bot did not opt in or a read failed (logged): a caller draws nothing for
    None."""
    if not path or not readiness_enabled():
        return None
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    try:
        facts = guild_facts(guild)
        if facts is None:
            return None
        manifest.ensure_valid()
        values = await reader(guild.id, core.switch_ready_settings(manifest, path))
        return core.evaluate_switch_ready(manifest, path, dict(values or {}), facts), facts
    except Exception:
        logger.exception("Readiness of switch %s failed in guild %s", path, guild.id)
        return None


async def switch_ready_judgement(path: str, guild: discord.Guild):
    """``(verdict, facts, causes)``: ``switch_ready_verdict`` plus the SAVED settings that
    keep the switch from being ready (the core's ``switch_ready_causes``, round E3,
    2026-12-22, "no dead ends"), or None when the bot did not opt in, a read failed
    (logged), or the check could not run at all (every problem of scope "unknown", round
    E3: a check that could not run never greys a switch out; the press stays the
    backstop and fails closed as before)."""
    if not path or not readiness_enabled():
        return None
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    try:
        facts = guild_facts(guild)
        if facts is None:
            return None
        manifest.ensure_valid()
        values = dict(await reader(guild.id, core.switch_ready_settings(manifest, path)) or {})
        verdict = core.evaluate_switch_ready(manifest, path, values, facts)
        if not verdict.ok and all(p.scope == "unknown" for p in verdict.problems):
            return None
        causes = core.switch_ready_causes(manifest, path, values, facts) if not verdict.ok else []
        return verdict, facts, causes
    except Exception:
        logger.exception("Readiness of switch %s failed in guild %s", path, guild.id)
        return None


def _ready_block(cog, verdict, guild: discord.Guild, facts, causes=()) -> tuple[str, Optional[str]]:
    """A verdict's text, then one line per saved setting that causes it (round E3,
    ``ReadyCause.text``: which setting, and that it can be switched off or cleared while
    the feature is off), with the grant sentence when a grant fixes it, and its link."""
    text = verdict.text()
    lines = [cause.text(bold=True) for cause in causes or ()]
    if lines:
        text = "\n\n".join([text, *dict.fromkeys(lines)])
    url = _verdict_link(verdict, guild, cog_client_id(cog), facts)
    return (with_grant_sentence(text) if url else text), url


async def _switch_is_on(path: str, guild_id: int) -> Optional[bool]:
    """Whether the switch at ``path`` is on as stored, or None when it could not be read."""
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    if manifest is None or reader is None:
        return None
    try:
        values = await reader(guild_id, [path])
        return bool(manifest.path_switch(path).is_on((values or {}).get(path)))
    except Exception:
        logger.exception("Could not read switch %s in guild %s", path, guild_id)
        return None


def _manifest_lock(node: PanelNode):
    """The manifest's ``SettingsLock`` for ``node.permission_lock``, or None (no field, no
    manifest or core, or a switch the manifest declares no lock for: logged)."""
    path = getattr(node, "permission_lock", None)
    if not path:
        return None
    manifest = permission_manifest()
    if manifest is None or _seam_binding("PERMISSION_VALUES") is None or permission_core() is None:
        return None
    finder = getattr(manifest, "lock_of_switch", None)
    lock = finder(path) if finder is not None else None
    if lock is None:
        logger.error("Panel node %s names permission_lock %r, which the manifest does not lock",
                     getattr(node, "key", "?"), path)
    return lock


def lock_covers_child(lock, child: PanelNode) -> bool:
    """Whether a lock covers ``child`` of the locking menu (``PanelNode.permission_lock``):
    never the child holding the master switch, a menu, a list, or a child that declares
    ``counts_as_setting=False`` (a one-shot such as an import of content); an ``action``
    only when it ``counts_as_setting``; every other kind (it holds a setting)."""
    if getattr(child, "permission_switch", None) == lock.switch:
        return False
    if child.kind in _NEVER_LOCKED_KINDS:
        return False
    if getattr(child, "counts_as_setting", None) is False:
        return False
    if child.kind == "action":
        return getattr(child, "counts_as_setting", None) is True
    return True


async def active_lock(node: PanelNode, guild_id: int):
    """The ``SettingsLock`` of ``node.permission_lock`` while its master switch is off, or
    None (not locked, no lock declared, or the switch could not be read: a page is never
    locked on a failed read; the save-time check refuses then instead)."""
    lock = _manifest_lock(node)
    if lock is None:
        return None
    on = await _switch_is_on(lock.switch, guild_id)
    if on is None or on:
        return None
    return lock


#: Round E3 (2026-12-22, "no dead ends"): the dropdown description of a child the lock
#: covers that still holds something to take back. Its way out stays open while the
#: feature is off (a lock never refuses a reduction), so the child is not locked.
REDUCIBLE_OPTION_TEXTS = {
    "off": "Locked until {label} is on - you can still switch it off",
    "clear": "Locked until {label} is on - you can still clear it",
    "remove": "Locked until {label} is on - you can still remove entries",
}


def _node_switch(node: PanelNode):
    """The ``Switch`` an on/off child is read as when judging a reduction: the manifest
    switch at its ``permission_switch`` (else ``permission_setting``), else, for an
    ``option_select``, the core's default ``Switch`` (on is True, "true", "on" or 1).
    None for any other child, or when the bot has no manifest or core."""
    manifest = permission_manifest()
    core = permission_core()
    if manifest is None or core is None:
        return None
    path = getattr(node, "permission_switch", None) or getattr(node, "permission_setting", None)
    try:
        if path:
            return manifest.path_switch(path)
        if node.kind == "option_select":
            return core.Switch(node.key)
    except Exception:
        logger.warning("Could not read the switch of panel node %s", getattr(node, "key", "?"),
                       exc_info=True)
    return None


async def _reduction_kind(child: PanelNode, guild_id: int) -> Optional[str]:
    """How ``child`` (a child a lock covers) can still be taken back while its feature is
    off, or None when nothing is stored to take back (round E3, 2026-12-22, "no dead
    ends"): "off" (an on/off option that is on: its Off choice), "clear" (a stored value
    with a Clear), "remove" (a map with entries to remove). A read that fails answers None
    (the child stays locked; nothing is drawn as open on a failed read). Never raises."""
    core = permission_core()
    if core is None:
        return None
    try:
        if child.kind == "dict_editor":
            if child.dict_remove_value is None or child.dict_get_values is None:
                return None
            return "remove" if core.has_value(dict(await child.dict_get_values(guild_id) or {})) else None
        if child.get_values is None:
            return None
        current = list(await child.get_values(guild_id) or [])
        if child.kind == "option_select":
            switch = _node_switch(child)
            return "off" if switch is not None and switch.is_on(current) else None
        if child.clear_values is not None and core.has_value(current):
            return "clear"
    except Exception:
        logger.warning("Could not read panel node %s in guild %s", getattr(child, "key", "?"),
                       guild_id, exc_info=True)
    return None


async def reducible_child_keys(node: PanelNode, guild_id: int, lock=None, *,
                               skip: Iterable[str] = ()) -> dict[str, str]:
    """``{child key: "off" | "clear" | "remove"}`` for the children ``node``'s ACTIVE lock
    covers that still hold something to take back (``_reduction_kind``, round E3,
    2026-12-22). Those open while the feature is off: their way out (switch it off, clear
    it, remove entries) is never refused, and setting anything new is refused at the save
    (``lock_save_refusal``). Empty for a node without ``permission_lock``, and while the
    switch is on. ``skip`` (round F1, 2026-12-23): child keys that are not read at all
    (children hidden while the feature is off)."""
    lock = lock if lock is not None else await active_lock(node, guild_id)
    if lock is None:
        return {}
    skipped = set(skip or ())
    found: dict[str, str] = {}
    for key, child in node.children.items():
        if key in skipped or not lock_covers_child(lock, child):
            continue
        kind = await _reduction_kind(child, guild_id)
        if kind is not None:
            found[key] = kind
    return found


@dataclass(frozen=True)
class LockPage:
    """What one draw of a menu page needs about its ``permission_lock``, read once
    (``lock_page_for``; round F1, 2026-12-23: the page used to read every covered child
    three times per draw). ``lock`` is the ACTIVE lock (None while the master switch is on,
    unreadable or undeclared: then everything else is empty); ``hidden`` the child keys
    hidden while the feature is off, in the menu's order (only for a bot that opted in with
    ``PERMISSION_LOCK_HIDES``); ``locked`` the covered children with nothing to take back
    (``locked_child_keys``); ``descriptions`` the dropdown words per covered child
    (``lock_descriptions``). A hidden child is in neither ``locked`` nor ``descriptions``,
    and nothing of it was read."""

    lock: Any = None
    hidden: tuple = ()
    locked: frozenset = frozenset()
    descriptions: Mapping = field(default_factory=dict)


#: The page of a menu without an active lock.
NO_LOCK_PAGE = LockPage()


async def _lock_state(node: PanelNode, lock, guild_id: int, hidden: tuple = ()) -> LockPage:
    """``LockPage`` for ``node`` under its active ``lock``: each covered child that is not
    ``hidden`` is read once (``reducible_child_keys``) and drawn locked or with its way out
    (round E3)."""
    open_keys = await reducible_child_keys(node, guild_id, lock, skip=hidden)
    locked: set[str] = set()
    found: dict[str, str] = {}
    for key, child in node.children.items():
        if key in hidden or not lock_covers_child(lock, child):
            continue
        if key not in open_keys:
            locked.add(key)
        template = REDUCIBLE_OPTION_TEXTS[open_keys[key]] if key in open_keys else LOCKED_OPTION_TEXT
        found[key] = template.format(label=lock.label)
    return LockPage(lock=lock, hidden=tuple(hidden), locked=frozenset(locked), descriptions=found)


async def locked_child_keys(node: PanelNode, guild_id: int) -> set[str]:
    """The keys of ``node``'s children its active lock covers (``lock_covers_child``) that
    hold nothing to take back (round E3: a child with a way out, ``reducible_child_keys``,
    stays open). Empty for a node without ``permission_lock``, and while the switch is on."""
    lock = await active_lock(node, guild_id)
    if lock is None:
        return set()
    return set((await _lock_state(node, lock, guild_id)).locked)


async def lock_descriptions(node: PanelNode, guild_id: int) -> dict[str, str]:
    """``{child key: dropdown description}`` for the children ``node``'s active lock
    covers (round E3, 2026-12-22): ``LOCKED_OPTION_TEXT`` for a locked child, a
    ``REDUCIBLE_OPTION_TEXTS`` line for one that can still be taken back. Only these keys:
    a child locked by the menu's older ``locked_children`` keeps the engine's own words
    (round E1 gave every locked child the lock's line). Empty without an active lock."""
    lock = await active_lock(node, guild_id)
    if lock is None:
        return {}
    return dict((await _lock_state(node, lock, guild_id)).descriptions)


async def lock_reason_for(node: PanelNode, child_key: str, guild_id: int) -> Optional[str]:
    """The lock text for ``child_key`` when ``node``'s active lock covers it, else None."""
    lock = await active_lock(node, guild_id)
    child = node.children.get(child_key)
    if lock is None or child is None or not lock_covers_child(lock, child):
        return None
    return lock.message(bold=True)


async def lock_save_refusal(node: PanelNode, parent: Optional[PanelNode],
                            guild: discord.Guild, values: Optional[list] = None, *,
                            clearing: bool = False) -> Optional[discord.ui.LayoutView]:
    """The backstop on EVERY write path of a child a lock covers (round E1; round E3,
    2026-12-22, every engine write path calls it: a picker's save, Clear and Create, a
    text field, a two-field form, an upload, a map entry, a grouped pick, an inline
    form). The lock notice when ``parent``'s lock covers ``node``, its master switch is
    off and the write sets or changes something, else None.

    Never refused (rule A, "no dead ends"): a reduction. ``clearing=True`` (a Clear, an
    emptied text, a removed map entry) passes without a read; ``values`` (the list about
    to be saved) passes when it equals what is stored or only takes something away
    (``core.is_reduction`` against ``node.get_values``, an on/off child read as its
    switch, ``_node_switch``). ``values`` None (a write whose value cannot be judged,
    such as a Create or a map entry being added) is a change.

    A switch, or a stored value, that cannot be read refuses (fail closed), since the
    write could not be checked. Nothing is read for a parent without ``permission_lock``."""
    if parent is None or not getattr(parent, "permission_lock", None):
        return None
    lock = _manifest_lock(parent)
    if lock is None or not lock_covers_child(lock, node):
        return None
    if clearing:
        return None
    failure = build_failure_notice_layout("Failed to save", f"Could not save **{node.label}**.")
    on = await _switch_is_on(lock.switch, guild.id)
    if on is None:
        return failure
    if on:
        return None
    if values is not None:
        core = permission_core()
        try:
            current = list(await node.get_values(guild.id) or []) if node.get_values else []
            after = list(values)
            if not core.setting_changed(current, after) or core.is_reduction(
                    current, after, _node_switch(node)):
                return None
        except Exception:
            logger.exception("Lock check of %s failed in guild %s", getattr(node, "key", "?"), guild.id)
            return failure
    return build_notice_layout(LOCKED_TITLE, lock.message(bold=True))


async def setting_lock_text(setting: str, guild_id: int, *, fail_closed: bool = False,
                            change: Optional[tuple] = None) -> Optional[str]:
    """The lock text (label in bold) when a ``SettingsLock`` covers the manifest
    ``setting`` and its master switch is off, else None: for a bespoke flow that draws its
    own pickers (``PanelFlow.lock_text``). A switch that cannot be read answers None, or
    the lock text with ``fail_closed`` (a handler about to write). None for a manifest
    without ``locks``.

    ``change`` (round E3, 2026-12-22): ``(before, after)``, the write a handler is about
    to make; None is answered when it changes nothing or only takes something away
    (``core.is_reduction``, the manifest's switch at ``setting`` when there is one), so a
    flow's Clear or Off is never refused (rule A, "no dead ends")."""
    manifest = permission_manifest()
    finder = getattr(manifest, "lock_for", None) if manifest is not None else None
    if finder is None or _seam_binding("PERMISSION_VALUES") is None:
        return None
    lock = finder(setting)
    if lock is None:
        return None
    if change is not None:
        core = permission_core()
        try:
            before, after = change
            switch = None
            if any(s.path == setting for f in manifest.features.values() for s in f.when):
                switch = manifest.path_switch(setting)
            if not core.setting_changed(before, after) or core.is_reduction(before, after, switch):
                return None
        except Exception:
            logger.warning("Could not judge the change to %s", setting, exc_info=True)
            if not fail_closed:
                return None
    on = await _switch_is_on(lock.switch, guild_id)
    if on is None:
        return lock.message(bold=True) if fail_closed else None
    return None if on else lock.message(bold=True)


async def feature_pending_texts(feature_key: str, guild: discord.Guild) -> list[str]:
    """The ``Pending`` texts of one feature that is on and still waits (the core's
    ``evaluate_pending``), for a bespoke flow (``PanelFlow.pending_texts``). Empty when the
    bot did not opt in with ``PERMISSION_READINESS``, and on any failure (logged)."""
    if not readiness_enabled():
        return []
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    try:
        if feature_key not in manifest.features:
            return []
        values = dict(await reader(guild.id, manifest.feature(feature_key).settings()) or {})
        return [p.text for p in core.evaluate_pending(manifest, feature_key, values)]
    except Exception:
        logger.exception("Pending notes of %s failed in guild %s", feature_key, guild.id)
        return []


async def switch_ready_block(cog, path: str, guild: discord.Guild) -> Optional[tuple[str, Optional[str]]]:
    """``(text, grant link or None)`` when the switch at ``path`` cannot be switched on now
    (``switch_ready_verdict``), for a bespoke flow that draws its own Enable button
    (``PanelFlow.ready_block``); None when it can, when the bot did not opt in, or when the
    check could not run. Since round E3 the text names a saved setting that causes it
    (``switch_ready_judgement``)."""
    judged = await switch_ready_judgement(path, guild)
    if judged is None or judged[0].ok:
        return None
    return _ready_block(cog, judged[0], guild, judged[1], judged[2])


async def pending_notices(node: PanelNode, guild: discord.Guild) -> list[tuple[str, Optional[str]]]:
    """The "Still to set up" blocks of a menu page (bot opted in with
    ``PERMISSION_READINESS``): each ``Pending`` note of its ``permission_feature`` and of
    its ``permission_pending`` features that are on and still wait (the core's
    ``evaluate_pending``), each text once. Empty on any failure (logged)."""
    keys = [k for k in (getattr(node, "permission_feature", None),
                        *(getattr(node, "permission_pending", ()) or ())) if k]
    if not keys or not readiness_enabled():
        return []
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    try:
        keys = [k for k in dict.fromkeys(keys) if k in manifest.features]
        paths = list(dict.fromkeys(p for k in keys for p in manifest.feature(k).settings()))
        values = dict(await reader(guild.id, paths) or {})
        texts: list[str] = []
        for key in keys:
            texts += [p.text for p in core.evaluate_pending(manifest, key, values)]
    except Exception:
        logger.exception("Pending notes of menu %s failed in guild %s", getattr(node, "key", "?"), guild.id)
        return []
    return [(f"**{PENDING_TITLE}**\n\n{text}", None) for text in dict.fromkeys(texts)]


async def readiness_note(cog, node: PanelNode, guild: discord.Guild,
                         toggle_state: Optional[bool], note: dict,
                         locked: Optional[set] = None) -> dict:
    """``note`` (a menu page's ``build_menu_view`` keywords) with round E1 added, for a bot
    opted in with ``PERMISSION_READINESS`` (``note`` unchanged otherwise):

    - a menu whose toggle is OFF and whose ``permission_feature`` the manifest declares:
      the switch the toggle sets is judged before the press (``switch_ready_verdict``);
      when the bot cannot honour it, its text becomes the page's "Missing permissions"
      note with the Grant permissions link, and ``toggle_disabled`` greys out Enable;
    - each on/off option child (``permission_switch``) that is off and not ``locked``:
      the same judgment, as a "Missing permissions" block naming the option (its On
      choice is still refused at the save, as before);
    - the page's ``Pending`` notes (``pending_notices``).

    Round E3 (2026-12-22): a menu toggle that names its switch (``permission_switch``,
    no feature of its own, ``menu_toggle_path``) is judged the same way; the note names a
    saved setting that causes it (``switch_ready_judgement``); a check that could not run
    (every problem "unknown") greys nothing out.

    A read that fails adds nothing. Never raises."""
    if not readiness_enabled():
        return note
    note = dict(note)
    notices = list(note.get("permission_notices") or [])
    try:
        toggle_path = menu_toggle_path(node) if node.toggle_set is not None else None
        if toggle_path is not None and toggle_state is False:
            judged = await switch_ready_judgement(toggle_path, guild)
            if judged is not None and not judged[0].ok:
                text, url = _ready_block(cog, judged[0], guild, judged[1], judged[2])
                note["permission_warning"] = text
                note.pop("permission_grant_url", None)
                if url:
                    note["permission_grant_url"] = url
                note["toggle_disabled"] = True
        for key, child in node.children.items():
            path = getattr(child, "permission_switch", None)
            if not path or child.kind != "option_select" or key in (locked or set()):
                continue
            if await _switch_is_on(path, guild.id) is not False:
                continue
            judged = await switch_ready_judgement(path, guild)
            if judged is None or judged[0].ok:
                continue
            text, url = _ready_block(cog, judged[0], guild, judged[1], judged[2])
            notices.append((f"**Missing permissions**\n\n**{child.label}** cannot be switched on yet. "
                            f"{text}", url))
    except Exception:
        logger.exception("Readiness note of menu %s failed in guild %s", getattr(node, "key", "?"), guild.id)
    notices += await pending_notices(node, guild)
    if notices:
        note["permission_notices"] = notices
    return note


# -- Round F1: settings hidden while their feature is off (2026-12-23) --------
#
# Owner rulings 2026-12-23: until a feature is enabled, its settings are hidden instead of
# drawn locked. Switched on, every option and menu is exactly as before: pressing Enable
# rebuilds the page with its settings. The other entries of that page (View Status, a
# test, a browse list, a sub-menu) are hidden too. Problems are never hidden: a SAVED
# setting that is the reason the master switch cannot be switched on (round E3's
# ``ReadyCause``) stays visible and reachable, so it can be cleared or switched off; a
# sub-menu holding one stays visible and, its own lock hiding the rest, shows only that
# setting. Saving does not change: ``lock_save_refusal`` and every write backstop stay.
#
# Opt-in: ``PERMISSION_LOCK_HIDES = True`` in the bot's ``admin/settings/bindings.py``
# (plus a manifest, ``PERMISSION_VALUES`` and the core) and ``PanelNode.permission_lock``
# on the menu. Without the binding nothing below reads anything, and every page is drawn
# exactly as before.


def lock_hides_enabled() -> bool:
    """True when the bot opted in with ``PERMISSION_LOCK_HIDES = True`` and has a manifest,
    ``PERMISSION_VALUES`` and the core. Anything but True is off. Never raises."""
    if _seam_binding("PERMISSION_LOCK_HIDES") is not True:
        return False
    return (permission_manifest() is not None and _seam_binding("PERMISSION_VALUES") is not None
            and permission_core() is not None)


async def _ready_cause_settings(switch: str, guild: discord.Guild) -> frozenset:
    """The SAVED settings that keep ``switch`` from being ready (round E3's causes,
    ``switch_ready_judgement``). Empty when it is ready, when the bot did not opt in to
    readiness, or when no judgement could be made (no judgement, no causes)."""
    judged = await switch_ready_judgement(switch, guild)
    if judged is None or judged[0].ok:
        return frozenset()
    return frozenset(cause.setting for cause in judged[2] or ())


def _holds_cause(child: PanelNode, causes: frozenset) -> bool:
    """Whether ``child`` is a cause (its ``permission_setting`` or ``permission_switch`` is
    one of ``causes``), or is a menu with a descendant that is one."""
    if not causes:
        return False
    for path in (getattr(child, "permission_setting", None), getattr(child, "permission_switch", None)):
        if path and path in causes:
            return True
    if child.kind == "menu":
        return any(_holds_cause(sub, causes) for sub in (child.children or {}).values())
    return False


def _hidden_keys(node: PanelNode, lock, causes: frozenset) -> tuple:
    """Every child of ``node`` while ``lock`` is active, in order, except the child holding
    the lock's master switch (``permission_switch``; hiding it would leave no way to switch
    the feature on) and a child that is, or holds, a cause (``_holds_cause``)."""
    return tuple(key for key, child in node.children.items()
                 if getattr(child, "permission_switch", None) != lock.switch
                 and not _holds_cause(child, causes))


async def hidden_child_keys(node: PanelNode, guild: discord.Guild) -> tuple:
    """The keys of ``node``'s children hidden now (round F1, 2026-12-23): empty unless the
    bot opted in (``lock_hides_enabled``) and ``node``'s lock is active (``active_lock``:
    its master switch readable and off; an unreadable switch hides nothing); otherwise every
    child except the master switch's and the causes (``_hidden_keys``). Nothing is read for
    a bot that did not opt in."""
    if not lock_hides_enabled():
        return ()
    lock = await active_lock(node, guild.id)
    if lock is None:
        return ()
    return _hidden_keys(node, lock, await _ready_cause_settings(lock.switch, guild))


async def lock_page_for(node: PanelNode, guild: discord.Guild) -> LockPage:
    """Everything one draw of ``node`` needs about its ``permission_lock``, read once:
    the active lock, the children hidden while the feature is off (opted-in bots), and,
    for the covered children left visible, which are locked and their dropdown words. Each
    such child's stored value is read once per draw (round F1 fixes the three reads per
    draw of round E3); a hidden child is not read at all. ``NO_LOCK_PAGE`` without an
    active lock."""
    lock = await active_lock(node, guild.id)
    if lock is None:
        return NO_LOCK_PAGE
    hidden: tuple = ()
    if lock_hides_enabled():
        hidden = _hidden_keys(node, lock, await _ready_cause_settings(lock.switch, guild))
    return await _lock_state(node, lock, guild.id, hidden)


async def lock_closes_child(node: PanelNode, child_key: str, guild: discord.Guild) -> bool:
    """Whether ``node``'s ``permission_lock`` keeps ``child_key`` from being drawn open now,
    for a gate before an inline picker is drawn open without a fresh pick: hidden (round
    F1, opted-in bots) or locked (covered with nothing to take back, as
    ``locked_child_keys`` answers). Reads only that child's stored value. False without an
    active lock."""
    child = node.children.get(child_key)
    lock = await active_lock(node, guild.id) if child is not None else None
    if lock is None:
        return False
    if lock_hides_enabled() and child_key in _hidden_keys(
            node, lock, await _ready_cause_settings(lock.switch, guild)):
        return True
    if not lock_covers_child(lock, child):
        return False
    return await _reduction_kind(child, guild.id) is None


async def hidden_pick_text(node: PanelNode, child_key: str, guild: discord.Guild) -> Optional[str]:
    """The lock text (label in bold) when ``child_key`` of ``node`` is hidden now, else
    None: a pick from a page drawn before the feature was switched off is refused like a
    locked one. Nothing is read for a bot that did not opt in."""
    if not lock_hides_enabled() or child_key not in node.children:
        return None
    lock = await active_lock(node, guild.id)
    if lock is None:
        return None
    if child_key not in _hidden_keys(node, lock, await _ready_cause_settings(lock.switch, guild)):
        return None
    return lock.message(bold=True)


async def setting_hidden(setting: str, guild: discord.Guild) -> bool:
    """Whether a bespoke flow hides the controls of manifest ``setting`` now
    (``PanelFlow.setting_hidden``): the bot opted in, a ``SettingsLock`` covers the
    setting, its master switch is readable and off, and the setting is not a cause of that
    switch not being ready. False otherwise (a switch that cannot be read hides nothing;
    the write handlers still refuse through ``setting_lock_text(fail_closed=True)``)."""
    if not lock_hides_enabled():
        return False
    manifest = permission_manifest()
    finder = getattr(manifest, "lock_for", None)
    lock = finder(setting) if finder is not None else None
    if lock is None:
        return False
    on = await _switch_is_on(lock.switch, guild.id)
    if on is None or on:
        return False
    return setting not in await _ready_cause_settings(lock.switch, guild)


# -- Round F2: what a saved setting needs is shown once the feature is on (2026-12-23) --


def saved_never_blocks() -> bool:
    """True when the bot's manifest declares ``saved_never_blocks`` (round F2, owner
    ruling "a saved setting should never prevent enabling of a feature"); False without a
    manifest or the declaration."""
    return getattr(permission_manifest(), "saved_never_blocks", False) is True


async def feature_switch_on_verdict(feature_key: str, path: str, guild: discord.Guild,
                                    value=True):
    """The verdict of switching ``path`` on for ``feature_key`` (``PanelFlow.
    switch_on_verdict``): the core's ``evaluate`` over the stored values with ``path`` at
    ``value``, exactly ``feature_verdict(overrides={path: value})``; for a manifest declaring
    ``saved_never_blocks`` (round F2, 2026-12-23) without what a saved setting causes
    (core ``without_saved_causes``), so only the switch's own needs refuse it. None when
    the bot has no manifest or a read failed (logged)."""
    state = await _feature_state(feature_key, guild)
    if state is None:
        return None
    try:
        values = dict(state.values)
        values[path] = value
        verdict = state.core.evaluate(state.manifest, feature_key, values, state.facts)
        if getattr(state.manifest, "saved_never_blocks", False) is True:
            verdict = state.core.without_saved_causes(state.manifest, path, feature_key,
                                                      verdict, values)
        return verdict
    except Exception:
        logger.exception("Switch-on check of %s failed in guild %s", feature_key, guild.id)
        return None


async def switched_on_option_notes(cog, node: PanelNode, guild: discord.Guild, note: dict,
                                   hidden: Optional[set] = None) -> dict:
    """``note`` with one "Missing permissions" block per on/off option child
    (``permission_switch``) that is ON as stored and whose features the bot cannot honour
    as stored (every feature ``Manifest.switch_check_features`` lists for it that is on,
    merged), for a manifest declaring ``saved_never_blocks`` (round F2, 2026-12-23):
    switching it on no longer waited for a saved setting (TheCodex's Auto-Delete Threads
    and the Announcement Channel), so the page says so before anything runs, with the
    Grant link. A problem the page already says (its feature note, an incident, an earlier
    option) is not repeated. A child in ``hidden`` is skipped. ``note`` unchanged
    otherwise, and when a read fails (logged)."""
    if not saved_never_blocks():
        return note
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    if core is None or reader is None:
        return note
    blocks: list[tuple[str, Optional[str]]] = []
    try:
        facts = None
        for key, child in (node.children or {}).items():
            path = getattr(child, "permission_switch", None)
            if not path or child.kind != "option_select" or key in (hidden or set()):
                continue
            if await _switch_is_on(path, guild.id) is not True:
                continue
            facts = facts if facts is not None else guild_facts(guild)
            if facts is None:
                return note
            keys = manifest.ensure_valid().switch_check_features(path)
            paths = list(dict.fromkeys(p for k in keys for item in manifest.chain(k)
                                       for p in item.settings()))
            values = dict(await reader(guild.id, [path, *paths]) or {})
            verdict = core.Verdict.merge(*(core.evaluate(manifest, k, values, facts) for k in keys))
            said = " ".join([str(note.get("permission_warning") or ""),
                             *(block[0] for block in note.get("permission_notices") or ()),
                             *(block[0] for block in blocks)])
            problems = [p for p in verdict.problems if p.text not in said]
            if not problems:
                continue
            verdict = core.Verdict(problems=problems)
            text = verdict.text()
            url = _verdict_link(verdict, guild, cog_client_id(cog), facts)
            if url is not None:
                text = with_grant_sentence(text)
            blocks.append((f"**{FEATURE_INCIDENT_TITLE}**\n\n**{child.label}** is on, but the bot "
                           f"cannot do it yet. {text}", url))
    except Exception:
        logger.exception("Switched-on notes of menu %s failed in guild %s",
                         getattr(node, "key", "?"), guild.id)
        return note
    if not blocks:
        return note
    note = dict(note)
    note["permission_notices"] = [*(note.get("permission_notices") or []), *blocks]
    return note


async def switch_page_note(cog, node: PanelNode, guild: discord.Guild,
                           toggle_state: Optional[bool], note: dict) -> dict:
    """``note`` with what the features a menu's switch started still lack, for a toggled
    menu (``menu_toggle_path``: its ``permission_feature``'s switch, or its own
    ``permission_switch`` as TheCodex's New Members), while it is on, for a manifest
    declaring ``saved_never_blocks`` (round F2, 2026-12-23). Enable no longer waits for a
    saved setting, so the page says what each switched-on sub-switch and each set channel
    or role needs before anything runs: every feature ``Manifest.switch_check_features
    (path)`` lists that is on as stored (but the menu's own feature, whose note the page
    already draws), evaluated over the stored values and merged (each text once). A
    problem the page already says is not repeated. Problems are the page's "Missing
    permissions" note with the grant sentence and link (after an older note, as a block of
    its own); warnings a "Permission warnings" block; an open incident block repeating a
    problem's text is dropped. ``note`` unchanged otherwise, and when a read fails
    (logged): a page is never lost to it."""
    if toggle_state is not True or node.toggle_set is None or not saved_never_blocks():
        return note
    path = menu_toggle_path(node)
    if not path:
        return note
    own = node_feature(node)
    core = permission_core()
    manifest = permission_manifest()
    reader = _seam_binding("PERMISSION_VALUES")
    if core is None or reader is None:
        return note
    try:
        facts = guild_facts(guild)
        if facts is None:
            return note
        keys = [key for key in manifest.ensure_valid().switch_check_features(path) if key != own]
        if not keys:
            return note
        paths = list(dict.fromkeys(p for key in keys for item in manifest.chain(key)
                                   for p in item.settings()))
        values = dict(await reader(guild.id, [path, *paths]) or {})
        verdict = core.Verdict.merge(*(core.evaluate(manifest, key, values, facts) for key in keys))
    except Exception:
        logger.exception("Switch page note of %s failed in guild %s", path, guild.id)
        return note
    said = str(note.get("permission_warning") or "")
    verdict = core.Verdict(problems=tuple(p for p in verdict.problems if p.text not in said),
                           warnings=tuple(p for p in verdict.warnings if p.text not in said))
    if verdict.ok and not verdict.warnings:
        return note
    note = dict(note)
    client_id = cog_client_id(cog)
    texts = {p.text for p in verdict.problems}
    notices = [block for block in note.get("permission_notices") or ()
               if not any(text and text in block[0] for text in texts)]
    added: list[tuple[str, Optional[str]]] = []
    if not verdict.ok:
        text = verdict.text()
        url = _verdict_link(verdict, guild, client_id, facts)
        if url is not None:
            text = with_grant_sentence(text)
        if note.get("permission_warning") is None:
            note["permission_warning"] = text
            if url is not None:
                note["permission_grant_url"] = url
        else:
            added.append((f"**{FEATURE_INCIDENT_TITLE}**\n\n{text}", url))
    if verdict.warnings:
        warnings_only = core.Verdict(problems=verdict.warnings)
        body = warnings_only.text()
        url = _verdict_link(warnings_only, guild, client_id, facts)
        if url:
            body = with_grant_sentence(body)
        added.append((f"**{FEATURE_WARNINGS_TITLE}**\n\n{body}", url))
    if added or notices or note.get("permission_notices"):
        note["permission_notices"] = [*added, *notices]
    return note


# -- Slash-command gate ------------------------------------------------------

@dataclass(frozen=True)
class NoticeStyle:
    """A bot's own presentation of a permission notice (2026-12-22, round D3: TheHost's
    game command notice and its games' auto-enable notice moved onto the engine). Pass
    it as ``style=`` to ``permission_gate``, ``action_refusal_notice`` or
    ``permission_notice_for`` (or ``styled_notice`` for a refusal found before any
    verdict); without it every notice is the engine's standard one, unchanged.

    The verdict, its problems and its Grant permissions link are the engine's; the style
    only says how they read:

    - ``title``; ``as_embed`` makes ``PermissionNotice.send`` draw the embed form.
    - The body (the Components v2 notice, and the embed's description when
      ``list_heading`` is None) is ``lead``, the problems and ``after`` as paragraphs
      (``"\\n\\n"``; an empty ``lead`` or ``after`` is left out), then ``grant_sentence``
      when the notice carries a link (None: no sentence, for a style whose ``fix_text``
      says it). The problems are the verdict's text, or, with ``list_heading``, one
      ``- name`` line per missing permission, Discord's label in the ``names_where``
      form ("server" or "channel").
    - ``{location}`` in ``lead`` or ``after`` reads ``location_named`` (its ``{name}``
      the channel's name) when the notice is about a channel the server still has, else
      ``location_default``.
    - The embed form: an orange embed with the title; its description is the body, or,
      with ``list_heading``, only ``lead`` and ``after`` (and ``grant_sentence``), the
      lines then a field named ``list_heading``; a ``fix_heading`` field holding
      ``fix_text``, or ``fix_text_with_link`` when there is a link; ``footer``; the link
      button in a classic View."""

    title: str = PERMISSION_GATE_TITLE
    as_embed: bool = False
    lead: str = ""
    after: str = ""
    list_heading: Optional[str] = None
    names_where: str = "server"
    fix_heading: Optional[str] = None
    fix_text: str = ""
    fix_text_with_link: Optional[str] = None
    footer: Optional[str] = None
    grant_sentence: Optional[str] = GRANT_LINK_SENTENCE
    location_named: str = "**{name}**"
    location_default: str = "this server"


def _style_paragraph(text: str, location: str) -> str:
    return text.replace("{location}", location)


def _style_text(style: NoticeStyle, location: str, problems: Optional[str],
                url: Optional[str]) -> str:
    """``lead``, ``problems`` (None: left out; kept even when empty) and ``after`` as
    paragraphs, then the style's grant sentence when there is a link. A list block (the
    problems of a ``list_heading`` style) is followed by a single newline, because
    Discord adds its own margin after a list."""
    parts: list[tuple[str, bool]] = []
    lead = _style_paragraph(style.lead, location)
    if lead:
        parts.append((lead, False))
    if problems is not None:
        parts.append((problems, style.list_heading is not None))
    after = _style_paragraph(style.after, location)
    if after:
        parts.append((after, False))
    text = ""
    after_list = False
    for index, (part, is_list) in enumerate(parts):
        if index:
            text += "\n" if after_list else "\n\n"
        text += part
        after_list = is_list
    if url and style.grant_sentence:
        if text:
            text += ("\n" if after_list else "\n\n") + style.grant_sentence
        else:
            text = style.grant_sentence
    return text


def _channel_name(guild: discord.Guild, channel) -> Optional[str]:
    """The name of the channel a notice is about (an object or an id), or None when
    there is none or the server no longer has it."""
    if not channel:
        return None
    found = channel if getattr(channel, "name", None) is not None else None
    if found is None:
        try:
            found = guild.get_channel(int(getattr(channel, "id", channel)))
        except (TypeError, ValueError, AttributeError):
            found = None
    return getattr(found, "name", None) or None


def _permission_label(name: str, where: str) -> str:
    """Discord's label for a permission, through the core (``display``) when it is there,
    else the engine's own table (the two are pinned equal)."""
    core = permission_core()
    display = getattr(core, "display", None) if core is not None else None
    return display(name, where) if display is not None else _display(name, where)


@dataclass(frozen=True)
class PermissionNotice:
    """A ready refusal for a slash command (``permission_gate``).

    ``body`` already carries the grant sentence when ``grant_url`` is set. Send it
    with ``send(interaction)``: ephemeral (fleet rule), as the response or, once
    the interaction is answered, as a followup. ``layout()`` is the Components
    v2 notice the engine uses everywhere; ``embed()`` is the classic form
    (an orange embed plus a link-button View).

    ``style`` (a ``NoticeStyle``, 2026-12-22) is the bot's own presentation, with
    ``lines`` (the missing permissions, or the bot's own sentences, for a list style)
    and ``location`` (``{location}`` in its text). Without it the notice is drawn
    exactly as before."""

    title: str
    body: str
    grant_url: Optional[str]
    verdict: Any
    style: Optional[NoticeStyle] = None
    lines: tuple = ()
    location: str = ""

    def layout(self) -> discord.ui.LayoutView:
        return build_notice_layout(self.title, self.body, link_url=self.grant_url)

    def embed(self) -> tuple[discord.Embed, Optional[discord.ui.View]]:
        style = self.style
        if style is None:
            description = self.body
        elif style.list_heading is not None:
            description = _style_text(style, self.location, None, self.grant_url)
        else:
            description = self.body
        embed = discord.Embed(title=self.title, description=description, color=discord.Color.orange())
        if style is not None:
            if style.list_heading is not None:
                embed.add_field(
                    name=style.list_heading,
                    value="\n".join(f"- {line}" for line in self.lines),
                    inline=False,
                )
            if style.fix_heading is not None:
                fix = style.fix_text
                if self.grant_url and style.fix_text_with_link is not None:
                    fix = style.fix_text_with_link
                embed.add_field(name=style.fix_heading, value=fix, inline=False)
            if style.footer:
                embed.set_footer(text=style.footer)
        if not self.grant_url:
            return embed, None
        view = discord.ui.View()
        view.add_item(discord.ui.Button(
            label=GRANT_PERMISSIONS_LABEL, style=discord.ButtonStyle.link, url=self.grant_url,
        ))
        return embed, view

    async def send(self, interaction: discord.Interaction, *, as_embed: Optional[bool] = None) -> None:
        if as_embed is None:
            as_embed = bool(self.style is not None and self.style.as_embed)
        if as_embed:
            embed, view = self.embed()
            kwargs: dict = {"embed": embed, "ephemeral": True}
            if view is not None:
                kwargs["view"] = view
        else:
            kwargs = {"view": self.layout(), "ephemeral": True}
        try:
            if interaction.response.is_done():
                await interaction.followup.send(**kwargs)
            else:
                await interaction.response.send_message(**kwargs)
        except discord.HTTPException as exc:
            logger.warning("Could not deliver a permission notice: %s", exc)


async def permission_gate(
    interaction: discord.Interaction, feature_key: str, *,
    channel=None, role=None, role_use: str = "assign", channel_setting: Optional[str] = None,
    style: Optional[NoticeStyle] = None,
) -> Optional[PermissionNotice]:
    """Check one feature before a slash command acts: ``evaluate_action`` for the
    interaction's server (its server needs, ``channel`` against the feature's
    channel need, the one at ``channel_setting`` or else the first, and ``role``
    used as ``role_use``). ``channel`` / ``role`` may be objects or ids.

    Returns a ``PermissionNotice`` (title ``PERMISSION_GATE_TITLE``, the core's
    text, the Grant permissions link for what is missing server-wide), or None
    when nothing is refused (warnings do not refuse a command). None too outside
    a server, without a manifest, or when the check itself fails (logged): a
    command is never blocked by the check breaking. ``style`` (a ``NoticeStyle``,
    2026-12-22) draws the notice the bot's way; None draws the standard notice.

    Usage::

        notice = await permission_gate(interaction, "uno", channel=interaction.channel)
        if notice is not None:
            await notice.send(interaction)
            return
    """
    guild = getattr(interaction, "guild", None)
    if guild is None:
        return None
    client = getattr(interaction, "client", None)
    client_id = getattr(client, "application_id", None) or getattr(interaction, "application_id", None)
    return action_refusal_notice(
        guild, feature_key, client_id, channel=channel, role=role, role_use=role_use,
        channel_setting=channel_setting, style=style,
    )


def action_refusal_notice(
    guild: discord.Guild, feature_key: str, client_id, *,
    channel=None, role=None, role_use: str = "assign", channel_setting: Optional[str] = None,
    style: Optional[NoticeStyle] = None,
) -> Optional[PermissionNotice]:
    """``permission_gate``'s check for a server and client id the caller already holds
    (2026-12-21, B7: a modal submit or a background path that has the guild but should
    not depend on the interaction's shape). Same verdict, notice and rules: None when
    nothing is refused, without a manifest, or when the check itself fails (logged).
    ``style`` as in ``permission_gate``; ``channel`` is also the notice's
    ``{location}``."""
    if guild is None:
        return None
    core = permission_core()
    manifest = permission_manifest()
    if core is None or manifest is None:
        logger.warning("permission_gate(%s) called without a permission manifest", feature_key)
        return None
    try:
        facts = guild_facts(guild)
        verdict = core.evaluate_action(
            manifest, feature_key, facts,
            channel_id=getattr(channel, "id", channel),
            channel_setting=channel_setting,
            role_id=getattr(role, "id", role),
            role_use=role_use,
        )
    except Exception:
        logger.exception("permission_gate(%s) failed in guild %s", feature_key, guild.id)
        return None
    if verdict.ok:
        return None
    return permission_notice_for(verdict, guild, client_id, facts=facts, style=style, channel=channel)


def permission_notice_for(verdict, guild: discord.Guild, client_id, *,
                          title: str = PERMISSION_GATE_TITLE, facts=None,
                          style: Optional[NoticeStyle] = None, channel=None,
                          ) -> Optional[PermissionNotice]:
    """The ``PermissionNotice`` for a refusal the bot already has (2026-12-21, B7): the
    verdict's text, plus the grant sentence and the Grant permissions link for what it
    lacks server-wide. ``permission_gate`` builds its notice through this. None when the
    verdict refuses nothing. ``facts`` defaults to the server's ``GuildFacts``.

    With ``style`` (2026-12-22) the notice is drawn the bot's way (``NoticeStyle``; its
    title wins over ``title``), the link still the verdict's; ``channel`` (an object or
    an id) is the channel the notice is about, for ``{location}``. Without it the
    notice is exactly as before."""
    if verdict is None or verdict.ok:
        return None
    if facts is None:
        try:
            facts = guild_facts(guild)
        except Exception:
            facts = None
    url = _verdict_link(verdict, guild, client_id, facts)
    if style is not None:
        lines = ()
        if style.list_heading is not None:
            lines = tuple(_permission_label(name, style.names_where) for name in verdict.missing())
        return _styled(style, verdict.text(), lines, guild, channel, url, verdict)
    body = verdict.text()
    if url:
        body = with_grant_sentence(body)
    return PermissionNotice(title=title, body=body, grant_url=url, verdict=verdict)


def _styled(style: NoticeStyle, text: str, lines: tuple, guild: discord.Guild, channel,
            url: Optional[str], verdict) -> PermissionNotice:
    name = _channel_name(guild, channel)
    location = style.location_named.replace("{name}", name) if name else style.location_default
    if style.list_heading is not None:
        problems = f"**{style.list_heading}**\n" + "\n".join(f"- {line}" for line in lines)
    else:
        problems = text
    return PermissionNotice(
        title=style.title, body=_style_text(style, location, problems, url),
        grant_url=url, verdict=verdict, style=style, lines=tuple(lines), location=location,
    )


def styled_notice(style: NoticeStyle, lines: Iterable[str], guild: discord.Guild, *,
                  channel=None) -> PermissionNotice:
    """A ``PermissionNotice`` in the bot's ``style`` for a refusal the bot found before
    there was any verdict to ask (2026-12-22; TheHost's game command notice when the Game
    Category is unset, gone or not a category): ``lines`` are its own sentences, shown
    where a list style shows the missing permissions (one ``- line`` each), or as
    paragraphs. No verdict, so no Grant permissions link."""
    lines = tuple(lines)
    return _styled(style, "\n\n".join(lines), lines, guild, channel, None, None)


def guard_refusal_notice(result, guild: discord.Guild, client_id, *,
                         title: str = PERMISSION_GATE_TITLE) -> Optional[PermissionNotice]:
    """The ``PermissionNotice`` for a call the runtime guard refused (a ``GuardResult``,
    2026-12-21, B7), so a command can tell the admin why the bot did not act: the
    verdict's notice (``permission_notice_for``), or, when Discord refused and the
    re-check finds nothing missing, the incident's own words (``FORBIDDEN_TEXT``) with no
    link. None for a call that went through. Never raises."""
    try:
        if result is None or getattr(result, "ok", True):
            return None
        verdict = getattr(result, "verdict", None)
        notice = permission_notice_for(verdict, guild, client_id, title=title)
        if notice is not None:
            return notice
        facts_module = _optional_module("storage.permissions.discord_facts")
        text = getattr(facts_module, "FORBIDDEN_TEXT", None) or (
            "Discord refused the bot's last attempt."
        )
        return PermissionNotice(title=title, body=text, grant_url=None, verdict=verdict)
    except Exception:
        logger.warning("Could not build a refusal notice", exc_info=True)
        return None
