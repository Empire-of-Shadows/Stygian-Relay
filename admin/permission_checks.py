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

import discord

from .views.panel_engine import PanelNode


# -- Display Helpers --------------------------------------------------------

_PERM_DISPLAY_NAMES: dict[str, str] = {
    "send_messages": "Send Messages",
    "embed_links": "Embed Links",
    "manage_channels": "Manage Channels",
    "manage_messages": "Manage Messages",
    "manage_roles": "Manage Roles",
    "read_message_history": "Read Message History",
    "add_reactions": "Add Reactions",
    "view_channel": "View Channel",
    "attach_files": "Attach Files",
    "use_external_emojis": "Use External Emojis",
    "mention_everyone": "Mention Everyone",
}


def _display(perm: str) -> str:
    """Return the human-readable label for a permission attribute name."""
    return _PERM_DISPLAY_NAMES.get(perm, perm.replace("_", " ").title())


# -- Validation Hooks -------------------------------------------------------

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
    required = node.required_channel_perms
    if not required:
        return True, None

    channel = guild.get_channel(channel_id)
    if channel is None:
        return False, "Could not find that channel. It may have been deleted."

    perms = channel.permissions_for(guild.me)
    missing = [name for name in required if not getattr(perms, name, False)]

    if not missing:
        return True, None

    missing_display = ", ".join(f"**{_display(p)}**" for p in missing)
    return False, (
        f"The bot is missing permissions in <#{channel_id}>:\n"
        f"{missing_display}\n\n"
        f"Grant these permissions to the bot in that channel's settings, then try again."
    )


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
    if getattr(guild.me.guild_permissions, permission, False):
        return True, None
    return False, (
        f"The bot is missing the **{_display(permission)}** server permission.\n\n"
        f"Grant it to the bot's role in Server Settings > Roles, then try again."
    )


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

_DANGEROUS_LABELS: dict[str, str] = {
    "administrator": "Administrator",
    "manage_guild": "Manage Server",
    "manage_roles": "Manage Roles",
    "manage_channels": "Manage Channels",
    "ban_members": "Ban Members",
    "kick_members": "Kick Members",
}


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
    Discord never lets anyone assign these), a role that is not below the
    bot's top role, and a role carrying a DANGEROUS_ROLE_PERMISSIONS permission
    (added 2026-11-20).

    Returns (True, None) if OK, (False, error_message) otherwise.
    """
    if not guild.me.guild_permissions.manage_roles:
        return False, (
            "The bot is missing the **Manage Roles** server permission.\n\n"
            "Grant it in Server Settings > Roles, then try again."
        )

    role = guild.get_role(role_id)
    if role is None:
        return False, "Could not find that role. It may have been deleted."

    if role.is_default():
        return False, (
            "**@everyone** cannot be used here - every member already has it, and "
            "Discord does not allow it to be assigned or removed.\n\n"
            "Pick a normal role instead."
        )

    if role.managed:
        return False, (
            f"**@{_md_name(role)}** is managed by an integration (a bot role, the "
            f"Server Booster role, or a subscription role), so Discord does not "
            f"allow anyone to assign it.\n\n"
            f"Pick a normal role instead."
        )

    if role >= guild.me.top_role:
        bot_role = guild.me.top_role
        return False, (
            f"The bot's highest role must be **above** **@{_md_name(role)}** in the role hierarchy.\n\n"
            f"**@{_md_name(role)}** is at position {role.position}, but the bot's top role "
            f"(**@{_md_name(bot_role)}**) is at position {bot_role.position}.\n"
            f"Move the bot's role higher in Server Settings > Roles."
        )

    dangerous = dangerous_role_message(role)
    if dangerous:
        return False, dangerous

    return True, None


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
        return False, "Could not find that role. It may have been deleted."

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
    if not node.requires_role_manage:
        return True, None

    return check_assignable_role(guild, role_id)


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
    required = node.required_guild_perms
    if not required:
        return True, None
    perms = guild.me.guild_permissions
    missing = [name for name in required if not getattr(perms, name, False)]
    if not missing:
        return True, None
    missing_display = ", ".join(f"**{_display(p)}**" for p in missing)
    return False, (
        f"The bot is missing server permissions:\n"
        f"{missing_display}\n\n"
        f"Grant them to the bot's role in Server Settings > Roles, then try again."
    )


def _as_id(raw) -> int | None:
    """A stored snowflake as an int, or None for anything that is not one."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def _node_permission_problems(node: PanelNode, guild: discord.Guild) -> list[str]:
    """Problems for one node's own declarations against its stored values."""
    problems: list[str] = []

    ok, err = check_guild_permissions(node, guild)
    if not ok:
        problems.append(err)

    if node.kind == "channel_select" and node.required_channel_perms and node.get_values:
        for raw in await node.get_values(guild.id) or []:
            channel_id = _as_id(raw)
            if channel_id is None or guild.get_channel(channel_id) is None:
                continue
            ok, err = check_channel_permissions(node, guild, channel_id)
            if not ok:
                problems.append(err)

    elif node.kind == "role_select" and node.requires_role_manage and node.get_values:
        for raw in await node.get_values(guild.id) or []:
            role_id = _as_id(raw)
            if role_id is None or guild.get_role(role_id) is None:
                continue
            ok, err = check_role_permissions(node, guild, role_id)
            if not ok:
                problems.append(err)

    elif node.kind == "dict_editor" and node.dict_get_values:
        channel_keys = node.dict_key_kind == "channel" and bool(node.required_channel_perms)
        role_values = node.dict_value_kind == "role"
        if channel_keys or role_values:
            entries = await node.dict_get_values(guild.id) or {}
            for key, value in entries.items():
                if channel_keys:
                    channel_id = _as_id(key)
                    if channel_id is not None and guild.get_channel(channel_id) is not None:
                        ok, err = check_channel_permissions(node, guild, channel_id)
                        if not ok:
                            problems.append(err)
                if role_values:
                    role_id = _as_id(value)
                    if role_id is not None and guild.get_role(role_id) is not None:
                        ok, err = check_assignable_role(guild, role_id)
                        if not ok:
                            problems.append(err)

    return problems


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
    problems = await _node_permission_problems(node, guild)
    if node.kind == "menu":
        for child in node.children.values():
            if child.kind == "menu":
                continue
            problems.extend(await _node_permission_problems(child, guild))
    for extra in node.permission_requires or ():
        if isinstance(extra, PanelNode):
            problems.extend(await feature_permission_problems(extra, guild))
        else:
            problems.extend(await extra(guild) or [])
    return list(dict.fromkeys(problems))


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
    """
    async def _validate(guild: discord.Guild, values: list) -> str | None:
        if not values or str(values[0]) != on_value:
            return None
        if on_value in {str(v) for v in await get_current(guild.id) or []}:
            return None
        problems: list[str] = []
        for check in checks:
            if isinstance(check, PanelNode):
                problems.extend(await feature_permission_problems(check, guild))
            else:
                problems.extend(await check(guild) or [])
        return join_permission_problems(list(dict.fromkeys(problems))) or None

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
    """
    async def _validate(guild: discord.Guild, values: list) -> str | None:
        already = {str(v) for v in await get_enabled(guild.id) or []}
        problems: list[str] = []
        for value in values:
            feature = features.get(str(value))
            if feature is None or str(value) in already:
                continue
            found = await feature_permission_problems(feature, guild)
            if found:
                problems.append(f"**{feature.label}** cannot be enabled yet.")
                problems.extend(found)
        return join_permission_problems(list(dict.fromkeys(problems))) or None

    return _validate
