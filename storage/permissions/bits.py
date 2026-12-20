# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""Discord permission bits, names and the install baseline (no discord import).

The one bit table for the fleet. Names are discord.py's ``discord.Permissions`` attribute
names, so a name written in a bot's permission manifest is the same name the panel passes
to ``getattr(perms, name)``. The engine test suite pins every entry against
``discord.Permissions.VALID_FLAGS``.

- ``PERMISSION_BITS``: every permission discord.py knows, canonical names AND discord.py's
  aliases (``read_messages`` is ``view_channel``, ``manage_permissions`` is
  ``manage_roles``...), each mapped to its bit. An alias maps to the same bit as its
  canonical name.
- ``CANONICAL``: the canonical name of every bit, in bit order. ``names_of`` answers in
  these names only.
- ``DISPLAY_NAMES``: Discord's own label for every permission as Server Settings > Roles
  shows it ("Manage Server", "Timeout Members", "View Channels"; owner ruling 2026-12-20:
  permissions use Discord's wording, no exceptions). ``CHANNEL_DISPLAY_NAMES``: the few
  labels a CHANNEL's permission settings show differently ("View Channel", "Manage
  Channel", "Manage Permissions"). ``display(name, where=)`` picks one. Exactly what
  ``admin_engine/permission_checks._display`` produces (a test pins every name in both
  forms), so a refusal built here reads exactly like one built there. A label change is a
  wording change for every bot: make it in BOTH engines.
- ``BASELINE``: the permissions top.gg's install grants (its @everyone set). A bot installs
  with these and asks for anything else when a feature needs it.
"""

from __future__ import annotations

from typing import Iterable, Optional

# (canonical name, bit), in bit order. Bit 47 is unused (Discord retired it).
_CANONICAL_BITS: tuple[tuple[str, int], ...] = (
    ("create_instant_invite", 0),
    ("kick_members", 1),
    ("ban_members", 2),
    ("administrator", 3),
    ("manage_channels", 4),
    ("manage_guild", 5),
    ("add_reactions", 6),
    ("view_audit_log", 7),
    ("priority_speaker", 8),
    ("stream", 9),
    ("view_channel", 10),
    ("send_messages", 11),
    ("send_tts_messages", 12),
    ("manage_messages", 13),
    ("embed_links", 14),
    ("attach_files", 15),
    ("read_message_history", 16),
    ("mention_everyone", 17),
    ("use_external_emojis", 18),
    ("view_guild_insights", 19),
    ("connect", 20),
    ("speak", 21),
    ("mute_members", 22),
    ("deafen_members", 23),
    ("move_members", 24),
    ("use_voice_activation", 25),
    ("change_nickname", 26),
    ("manage_nicknames", 27),
    ("manage_roles", 28),
    ("manage_webhooks", 29),
    ("manage_expressions", 30),
    ("use_application_commands", 31),
    ("request_to_speak", 32),
    ("manage_events", 33),
    ("manage_threads", 34),
    ("create_public_threads", 35),
    ("create_private_threads", 36),
    ("use_external_stickers", 37),
    ("send_messages_in_threads", 38),
    ("use_embedded_activities", 39),
    ("moderate_members", 40),
    ("view_creator_monetization_analytics", 41),
    ("use_soundboard", 42),
    ("create_expressions", 43),
    ("create_events", 44),
    ("use_external_sounds", 45),
    ("send_voice_messages", 46),
    ("set_voice_channel_status", 48),
    ("send_polls", 49),
    ("use_external_apps", 50),
    ("pin_messages", 51),
    ("bypass_slowmode", 52),
)

#: discord.py's other attribute names for the same bits: alias -> canonical name.
ALIASES: dict[str, str] = {
    "read_messages": "view_channel",
    "external_emojis": "use_external_emojis",
    "manage_permissions": "manage_roles",
    "manage_emojis": "manage_expressions",
    "manage_emojis_and_stickers": "manage_expressions",
    "external_stickers": "use_external_stickers",
    "create_polls": "send_polls",
}

#: Canonical permission names in bit order.
CANONICAL: tuple[str, ...] = tuple(name for name, _bit in _CANONICAL_BITS)

#: Every discord.py permission attribute name (canonical and alias) -> its bit value.
PERMISSION_BITS: dict[str, int] = {name: 1 << bit for name, bit in _CANONICAL_BITS}
PERMISSION_BITS.update({alias: PERMISSION_BITS[target] for alias, target in ALIASES.items()})

#: Every bit this table knows, OR-ed together.
ALL_BITS: int = 0
for _name in CANONICAL:
    ALL_BITS |= PERMISSION_BITS[_name]
del _name

#: Discord's label for each canonical permission in Server Settings > Roles. Equal, name for
#: name, to what ``admin_engine/permission_checks._display`` returns (pinned by a test).
DISPLAY_NAMES: dict[str, str] = {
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

#: Where a channel's own permission settings name a permission differently from Server
#: Settings > Roles. Every other permission reads the same in both places.
CHANNEL_DISPLAY_NAMES: dict[str, str] = {
    "view_channel": "View Channel",
    "manage_channels": "Manage Channel",
    "manage_roles": "Manage Permissions",
}

#: The places a permission is named in: Server Settings > Roles, or a channel's settings.
DISPLAY_PLACES: frozenset[str] = frozenset({"server", "channel"})

#: What top.gg's install grants (its @everyone set). Anything else is elevated and must be
#: asked for by the feature that needs it.
BASELINE: frozenset[str] = frozenset({
    "view_channel",
    "change_nickname",
    "send_messages",
    "create_public_threads",
    "create_private_threads",
    "send_messages_in_threads",
    "embed_links",
    "attach_files",
    "add_reactions",
    "use_external_emojis",
    "use_external_stickers",
    "read_message_history",
    "use_application_commands",
    "connect",
    "speak",
    "stream",
    "use_voice_activation",
})


def is_known(name: str) -> bool:
    """True when ``name`` is a discord.py permission attribute name (canonical or alias)."""
    return isinstance(name, str) and name in PERMISSION_BITS


def canonical(name: str) -> str:
    """The canonical name for ``name`` (an alias resolves to its target). Raises
    ``KeyError`` for a name Discord does not know."""
    if not is_known(name):
        raise KeyError(f"unknown Discord permission name: {name!r}")
    return ALIASES.get(name, name)


def bits_of(names: Iterable[str]) -> int:
    """The permission value with every bit ``names`` names set. Raises ``KeyError`` on a
    name Discord does not know, so a typo in a manifest is loud, never a silent zero."""
    value = 0
    for name in names or ():
        if not is_known(name):
            raise KeyError(f"unknown Discord permission name: {name!r}")
        value |= PERMISSION_BITS[name]
    return value


def names_of(value: Optional[int]) -> list[str]:
    """The canonical names of the bits set in ``value``, in bit order. Bits this table does
    not know are ignored; None or 0 gives an empty list. Administrator is listed as itself,
    not expanded."""
    if not value:
        return []
    value = int(value)
    return [name for name in CANONICAL if value & PERMISSION_BITS[name]]


def display(name: str, where: str = "server") -> str:
    """Discord's label for a permission name, exactly as ``permission_checks._display``
    gives it.

    ``where`` is "server" (Server Settings > Roles, the default: server-wide, role and
    grant texts) or "channel" (a channel's permission settings: a text about permissions
    in one channel). A name in no table reads as itself with underscores as spaces,
    title-cased. An alias reads as the permission it names ("read_messages" as View
    Channels). Raises ``ValueError`` for any other ``where``.
    """
    if where not in DISPLAY_PLACES:
        raise ValueError(f"unknown display place {where!r}")
    name = ALIASES.get(name, name)
    if where == "channel" and name in CHANNEL_DISPLAY_NAMES:
        return CHANNEL_DISPLAY_NAMES[name]
    return DISPLAY_NAMES.get(name, name.replace("_", " ").title())


def has(value: Optional[int], name: str) -> bool:
    """True when the permission value ``value`` grants ``name``.

    Administrator grants every permission (Discord's rule), so a value carrying the
    Administrator bit has everything. None (not known) has nothing; a caller that must fail
    open checks for None itself before asking. An unknown name raises ``KeyError``.
    """
    if value is None:
        return False
    if not is_known(name):
        raise KeyError(f"unknown Discord permission name: {name!r}")
    value = int(value)
    if value & PERMISSION_BITS["administrator"]:
        return True
    return bool(value & PERMISSION_BITS[name])


def raw_has(value: Optional[int], name: str) -> bool:
    """True when the bit for ``name`` itself is set in ``value``, with no Administrator
    shortcut. For reading what a ROLE carries (the dangerous-role rule lists each
    dangerous bit a role actually has, as ``getattr(role.permissions, name)`` does)."""
    if value is None:
        return False
    if not is_known(name):
        raise KeyError(f"unknown Discord permission name: {name!r}")
    return bool(int(value) & PERMISSION_BITS[name])
