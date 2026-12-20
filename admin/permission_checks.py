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
    "pin_messages": "Pin Messages",
    # Discord's own labels where the title-cased attribute name differs from what an admin
    # sees in Server Settings > Roles (2026-12-20; checked against Discord's role guide,
    # its developer docs and its support articles). Kept equal to
    # storage_engine/permissions/bits.DISPLAY_NAMES, which a test pins.
    "create_instant_invite": "Create Invite",
    "kick_members": "Kick, Approve, and Reject Members",
    "manage_guild": "Manage Server",
    "stream": "Video",
    "send_tts_messages": "Send Text-to-Speech Messages",
    "use_voice_activation": "Use Voice Activity",
    "send_messages_in_threads": "Send Messages in Threads",
    "use_embedded_activities": "Use Activities",
    "moderate_members": "Timeout Members",
    "send_polls": "Create Polls",
}


def _display(perm: str) -> str:
    """Return the human-readable label for a permission attribute name."""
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

def _channel_check(
    node: PanelNode, guild: discord.Guild, channel_id: int,
) -> tuple[str | None, list[str]]:
    """``check_channel_permissions`` as (error or None, missing names)."""
    required = node.required_channel_perms
    if not required:
        return None, []

    channel = guild.get_channel(channel_id)
    if channel is None:
        return "Could not find that channel. It may have been deleted.", []

    perms = channel.permissions_for(guild.me)
    missing = [name for name in required if not getattr(perms, name, False)]

    if not missing:
        return None, []

    missing_display = ", ".join(f"**{_display(p)}**" for p in missing)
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
        return "Could not find that role. It may have been deleted.", []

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

    if role >= guild.me.top_role:
        bot_role = guild.me.top_role
        return (
            f"The bot's highest role must be **above** **@{_md_name(role)}** in the role hierarchy.\n\n"
            f"**@{_md_name(role)}** is at position {role.position}, but the bot's top role "
            f"(**@{_md_name(bot_role)}**) is at position {bot_role.position}.\n"
            f"Move the bot's role higher in Server Settings > Roles."
        ), []

    dangerous = dangerous_role_message(role)
    if dangerous:
        return dangerous, []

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
    Discord never lets anyone assign these), a role that is not below the
    bot's top role, and a role carrying a DANGEROUS_ROLE_PERMISSIONS permission
    (added 2026-11-20).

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


def with_grant_sentence(body: str) -> str:
    """``body`` followed by ``GRANT_LINK_SENTENCE``, for a notice that shows the link."""
    return f"{body}\n\n{GRANT_LINK_SENTENCE}" if body else GRANT_LINK_SENTENCE
