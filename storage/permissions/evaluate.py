# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""The permission evaluator: a manifest feature against facts about one server.

No discord import. The caller pre-fetches what Discord says about the server into a
``Facts`` object (the bot fills one from the discord.py cache with
``discord_facts.GuildFacts``; a dashboard fills ``StaticFacts`` from its Discord cache) and
resolves the feature's stored settings into ``values`` (dotted path -> stored or
about-to-be-saved value; ``Manifest.settings()`` lists the paths). ``evaluate`` answers with
a ``Verdict``: the problems (refusals), the warnings, and for each the permission names and
whether a grant (Discord's authorize page) fixes it.

The text of every problem with an equivalent in ``admin_engine/permission_checks.py`` is
that module's text, character for character (pinned by tests that run both on one server),
so a refusal reads the same whichever engine produced it.

Fail open or closed:
- A bot-ability check (does the bot hold X server-wide or in this channel) fails OPEN when
  the bits are not known (None): it is a convenience, and the runtime guard records the
  real failure.
- Anything about a role the bot ASSIGNS or that GRANTS ACCESS fails CLOSED when the role
  list, the bot's server permissions or its place in the hierarchy are not known: a
  "Could not check that role" problem, which no grant fixes.
- Taking a role away (``evaluate_action(..., role_use="remove")``) is a bot-ability check:
  it fails OPEN, and never applies the dangerous-role rule.
- A stored channel or role that no longer exists is skipped: that is "not configured", not
  a permission problem, and the feature's own summary says so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Protocol, Sequence

from .bits import bits_of, display, has, raw_has
from .manifest import (
    ChannelNeed, Feature, Manifest, RoleNeed, SettingsLock, Switch, has_value, read_ids,
)

#: "setting" (2026-12-21): a ``Required`` setting left unset (``evaluate_required``);
#: no permission fixes it, an admin picking the setting does.
Scope = Literal["server", "channel", "role", "unknown", "setting"]

# -- Wording shared with admin_engine/permission_checks.py ------------------------------

#: The same list as ``permission_checks.DANGEROUS_ROLE_PERMISSIONS`` (owner ruling
#: 2026-11-20): a role the bot hands out must not carry any of these. A test pins the two.
DANGEROUS_ROLE_PERMISSIONS: tuple[str, ...] = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
)

#: Each dangerous permission's server label (what Server Settings > Roles shows, where the
#: admin would remove it from the role). Equal to ``permission_checks._DANGEROUS_LABELS``.
_DANGEROUS_LABELS: dict[str, str] = {p: display(p) for p in DANGEROUS_ROLE_PERMISSIONS}

_AUTHORIZE_URL = (
    "https://discord.com/oauth2/authorize?client_id={client_id}"
    "&scope=bot+applications.commands&permissions={permissions}"
    "&guild_id={guild_id}&disable_guild_select=true"
)

# discord.utils.escape_markdown(text) with its defaults (as_needed=False,
# ignore_links=True), copied so this module needs no discord import. A test compares the
# two on awkward role names.
_URL_REGEX = r'(?P<url><[^: >]+:\/[^ >]+>|(?:https?|steam):\/\/[^\s<]+[^<.,:;\"\'\]\s])'
_MARKDOWN_STOCK_REGEX = r'(?P<markdown>[_\\~|\*`]|^>(?:>>)?\s|\[.+\]\(.+\)|^#{1,3}|^\s*-)'
_ESCAPE_REGEX = re.compile(f'(?:{_URL_REGEX}|{_MARKDOWN_STOCK_REGEX})', re.MULTILINE)


def escape_markdown(text: str) -> str:
    """``discord.utils.escape_markdown(text)``: a ``*`` or ``_`` in a role name is shown as
    typed instead of turning the rest of the message bold or italic."""

    def _replace(match: "re.Match[str]") -> str:
        url = match.group("url")
        if url:
            return url
        return "\\" + match.group("markdown")

    return _ESCAPE_REGEX.sub(_replace, text or "")


def _bold_list(names: Iterable[str], where: str = "server") -> str:
    """The names as bold labels, in the form Discord shows ``where`` ("server" for Server
    Settings > Roles, "channel" for a channel's permission settings)."""
    return ", ".join(f"**{display(n, where)}**" for n in names)


def server_permissions_text(missing: Sequence[str]) -> str:
    """The refusal for server-wide permissions a feature needs
    (``permission_checks._guild_check``)."""
    return (
        f"The bot is missing server permissions:\n"
        f"{_bold_list(missing)}\n\n"
        f"Grant them to the bot's role in Server Settings > Roles, then try again."
    )


def server_permission_text(name: str) -> str:
    """The refusal for ONE server permission a button needs before anything is typed, such
    as Create Channel (``permission_checks._bot_guild_check``)."""
    return (
        f"The bot is missing the **{display(name)}** server permission.\n\n"
        f"Grant it to the bot's role in Server Settings > Roles, then try again."
    )


def channel_permissions_text(channel_id: Any, missing: Sequence[str]) -> str:
    """The refusal for permissions missing in a channel (``permission_checks._channel_check``).
    The labels are the channel settings' own (the admin fixes it there)."""
    return (
        f"The bot is missing permissions in <#{channel_id}>:\n"
        f"{_bold_list(missing, 'channel')}\n\n"
        f"Grant these permissions to the bot in that channel's settings, then try again."
    )


MANAGE_ROLES_TEXT = (
    "The bot is missing the **Manage Roles** server permission.\n\n"
    "Grant it in Server Settings > Roles, then try again."
)

ASSIGN_EVERYONE_TEXT = (
    "**@everyone** cannot be used here - every member already has it, and "
    "Discord does not allow it to be assigned or removed.\n\n"
    "Pick a normal role instead."
)

ACCESS_EVERYONE_TEXT = (
    "**@everyone** cannot be used here - every member holds it, so this "
    "would grant access to the entire server.\n\n"
    "Pick a normal role instead."
)

ASSIGN_UNKNOWN_TEXT = (
    "Could not check that role: the server's roles, or the bot's place among them, "
    "could not be read right now, so the bot will not hand it out yet.\n\n"
    "Try again in a moment."
)

ACCESS_UNKNOWN_TEXT = (
    "Could not check that role: the server's roles could not be read right now, so it "
    "cannot be confirmed that the role is safe to grant access with.\n\n"
    "Try again in a moment."
)

# A picked channel or role that no longer exists (``permission_checks`` words them the
# same: ``CHANNEL_GONE_TEXT`` / ``ROLE_GONE_TEXT``). Only ``evaluate_setting(...,
# refuse_missing=True)`` says them; everywhere else a missing id is skipped.
CHANNEL_GONE_TEXT = "Could not find that channel. It may have been deleted."
ROLE_GONE_TEXT = "Could not find that role. It may have been deleted."

#: The refusal of a switch going on while a ``Required`` setting is unset (2026-12-21),
#: unless the declaration words its own: ``{feature}`` is the feature's label,
#: ``{label}`` the setting's.
REQUIRED_TEXT = (
    "**{feature}** cannot be switched on until a **{label}** is set.\n\n"
    "Pick or create one under **{label}**, then try again."
)

#: What the admin is told when clearing a ``Required(clear_turns_off=True)`` setting
#: switched its feature off in the same save (2026-12-21). ``{feature}`` and ``{label}``
#: as in ``REQUIRED_TEXT``; ``RequiredClear.text`` fills them, in bold for the panel and
#: plain for a dashboard page.
REQUIRED_CLEARED_TEXT = (
    "Clearing the {label} switched {feature} off, since it cannot run without one. "
    "Pick or create a {label} before switching it on again."
)


def assign_managed_text(role_name: str) -> str:
    n = escape_markdown(role_name)
    return (
        f"**@{n}** is managed by an integration (a bot role, the "
        f"Server Booster role, or a subscription role), so Discord does not "
        f"allow anyone to assign it.\n\n"
        f"Pick a normal role instead."
    )


def remove_managed_text(role_name: str) -> str:
    """The refusal for taking away a role an integration manages (``role_use="remove"``,
    2026-12-21). No ``permission_checks`` equivalent: the admin engine never removes roles."""
    n = escape_markdown(role_name)
    return (
        f"**@{n}** is managed by an integration (a bot role, the "
        f"Server Booster role, or a subscription role), so Discord does not "
        f"allow anyone to remove it.\n\n"
        f"Pick a normal role instead."
    )


def access_managed_text(role_name: str) -> str:
    n = escape_markdown(role_name)
    return (
        f"**@{n}** is managed by an integration (a bot role, the "
        f"Server Booster role, or a subscription role). Discord grants it "
        f"automatically, so access through it would not be under your "
        f"control.\n\nPick a normal role instead."
    )


def hierarchy_text(role_name: str, role_position: int,
                   bot_role_name: Optional[str], bot_position: int) -> str:
    n = escape_markdown(role_name)
    bot = f" (**@{escape_markdown(bot_role_name)}**)" if bot_role_name is not None else ""
    return (
        f"The bot's highest role must be **above** **@{n}** in the role hierarchy.\n\n"
        f"**@{n}** is at position {role_position}, but the bot's top role{bot} "
        f"is at position {bot_position}.\n"
        f"Move the bot's role higher in Server Settings > Roles."
    )


def dangerous_role_labels(role_permissions: Optional[int]) -> list[str]:
    """Readable names of the dangerous permissions a role's bits carry (empty if none)."""
    return [_DANGEROUS_LABELS[p] for p in DANGEROUS_ROLE_PERMISSIONS if raw_has(role_permissions, p)]


def dangerous_role_text(role_name: str, labels: Sequence[str]) -> str:
    return (
        f"**@{escape_markdown(role_name)}** has {', '.join(labels)}, so the bot will not hand it out: "
        f"members would get those powers without an admin choosing them.\n\n"
        f"Pick a role without them, or remove them from the role in Server Settings > Roles."
    )


def ping_warning_text(role_name: str, channel_id: Any = None) -> str:
    """The warning for a role the bot pings but whose ping Discord would drop. It leads with
    the channel override for the bot, which opens the least, and names making the role
    mentionable second, with what that costs (owner, 2026-12-29)."""
    place = f"<#{channel_id}>" if channel_id is not None else "the channel it posts in"
    where = f" in <#{channel_id}>" if channel_id is not None else ""
    label = display("mention_everyone", "channel" if channel_id is not None else "server")
    return (
        f"**@{escape_markdown(role_name)}** will not be pinged: it is not mentionable, and the bot "
        f"is missing the **{label}** permission{where}.\n\n"
        f"Best fix: in the settings of {place}, open Permissions, add the bot's role and allow "
        f"**{label}**. That applies to the bot, in that channel only.\n\n"
        f"You can also switch on **Allow anyone to @mention this role** in "
        f"Server Settings > Roles, but then every member can ping it."
    )


def optional_server_text(missing: Sequence[str]) -> str:
    return (
        f"The bot is missing optional server permissions:\n"
        f"{_bold_list(missing)}\n\n"
        f"The feature works without them, but what they add stays off until they are "
        f"granted to the bot's role in Server Settings > Roles."
    )


def optional_channel_text(channel_id: Any, missing: Sequence[str]) -> str:
    return (
        f"The bot is missing optional permissions in <#{channel_id}>:\n"
        f"{_bold_list(missing, 'channel')}\n\n"
        f"The feature works without them, but what they add stays off until they are "
        f"granted to the bot in that channel's settings."
    )


def join_permission_problems(problems: Sequence[str]) -> str:
    """Several problem messages as one notice body (``permission_checks``' join)."""
    return "\n\n".join(problems)


# -- Facts ----------------------------------------------------------------------------


@dataclass(frozen=True)
class RoleFacts:
    """What the evaluator needs to know about one role. ``permissions`` are the role's own
    bits (not resolved through Administrator)."""

    id: str
    name: str
    position: int
    managed: bool = False
    is_default: bool = False
    mentionable: bool = False
    permissions: int = 0


class Facts(Protocol):
    """What Discord says about one server, pre-fetched by the caller. Every method is
    synchronous and must not do I/O.

    - ``server_perms()``: the bot's resolved server-wide bits (Administrator already
      expanded or not, ``bits.has`` handles both), None when not known.
    - ``channel_perms(id)``: the bot's resolved bits in that channel, None when the channel
      is gone or the bits are not known.
    - ``channel_known(id)``: True when the channel exists, False when it is known to be
      gone, None when that cannot be told.
    - ``role(id)``: the role, or None when it does not exist (or is not known).
    - ``role_list_known()``: False when the server's roles could not be read at all.
    - ``bot_top_position()`` / ``bot_top_role()``: the bot's highest role (its position,
      and the role itself for its name and the tie-break Discord applies at one position),
      None when not known.
    - ``self_role_perms()``: the bits of the bot's own managed role (what a grant link
      must keep), 0 when it is known to hold none, None when that is not known (no grant
      link is built then).
    """

    guild_id: str

    def server_perms(self) -> Optional[int]: ...

    def channel_perms(self, channel_id: str) -> Optional[int]: ...

    def channel_known(self, channel_id: str) -> Optional[bool]: ...

    def role(self, role_id: str) -> Optional[RoleFacts]: ...

    def role_list_known(self) -> bool: ...

    def bot_top_position(self) -> Optional[int]: ...

    def bot_top_role(self) -> Optional[RoleFacts]: ...

    def self_role_perms(self) -> Optional[int]: ...


@dataclass
class StaticFacts:
    """``Facts`` from plain data, for a dashboard (filled from its Discord cache) and tests.

    ``channels`` maps a channel id to the bot's bits there (None: the channel exists but
    the bits are not known); a channel id not in it is gone, unless ``channels_known`` is
    False. ``roles`` maps a role id to its ``RoleFacts``.
    """

    guild_id: str
    server: Optional[int] = None
    channels: dict[str, Optional[int]] = field(default_factory=dict)
    channels_known: bool = True
    roles: dict[str, RoleFacts] = field(default_factory=dict)
    roles_known: bool = True
    top_role: Optional[RoleFacts] = None
    self_role: Optional[int] = None

    def server_perms(self) -> Optional[int]:
        return self.server

    def channel_perms(self, channel_id: str) -> Optional[int]:
        return self.channels.get(str(channel_id))

    def channel_known(self, channel_id: str) -> Optional[bool]:
        if str(channel_id) in self.channels:
            return True
        return False if self.channels_known else None

    def role(self, role_id: str) -> Optional[RoleFacts]:
        return self.roles.get(str(role_id))

    def role_list_known(self) -> bool:
        return self.roles_known

    def bot_top_position(self) -> Optional[int]:
        return self.top_role.position if self.top_role is not None else None

    def bot_top_role(self) -> Optional[RoleFacts]:
        return self.top_role

    def self_role_perms(self) -> Optional[int]:
        return self.self_role


# -- The verdict ----------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """One thing the bot cannot do, or (in ``Verdict.warnings``) will do less well.

    ``missing``: the permission names it is about (empty when no permission fixes it, such
    as a role above the bot). ``grant``: those of them a grant fixes, because the bot lacks
    them SERVER-WIDE; ``fixable_by_grant`` is ``bool(grant)``. A channel problem whose
    names the bot holds server-wide is an overwrite in that channel: ``scope`` "channel",
    nothing to grant. ``feature`` is the manifest feature that declared the need,
    ``setting`` the stored setting it came from (None for server-wide needs).
    ``channel``: the channel a "missing permissions in <#channel>" problem (or optional
    warning) is about, None for every other problem; ``evaluate_setting`` uses it to say
    one channel once. Not compared and not shown, so a Problem equals what it equalled.
    ``refusal`` (2026-12-21): the ``manifest.Refusal`` of the channel need that found it,
    None for every other problem; ``title``: the notice title that refusal declares, set
    only on the problem ``evaluate_setting`` words with it (a panel uses it as the title).
    Neither is compared or shown either.
    """

    text: str
    missing: tuple[str, ...]
    scope: Scope
    fixable_by_grant: bool
    feature: str
    setting: Optional[str] = None
    grant: tuple[str, ...] = ()
    channel: Any = field(default=None, compare=False, repr=False)
    refusal: Any = field(default=None, compare=False, repr=False)
    title: Optional[str] = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.fixable_by_grant and not self.grant:
            object.__setattr__(self, "grant", tuple(self.missing))
        if self.grant and not self.fixable_by_grant:
            object.__setattr__(self, "fixable_by_grant", True)


def grant_url(client_id: Any, guild_id: Any, self_role_perms: Optional[int],
              names: Iterable[str]) -> Optional[str]:
    """Discord's authorize link that grants ``names`` to the bot in one server, or None.

    Same URL and rule as ``permission_checks.grant_permissions_url``: the requested
    permissions are the bot's managed role permissions plus the named ones, because
    re-authorizing sets that role to exactly what is requested. ``self_role_perms`` is 0
    when the bot is KNOWN to hold no managed role (installed with no permissions);
    None means it is not known, and then there is no link, because a link requesting
    only the named permissions would strip that role of everything else (2026-12-20).
    ``names`` must already be the ones lacking server-wide (``Verdict.missing_server()``).
    None when there is no client id, the role is unknown, or nothing to grant.
    """
    if not client_id or self_role_perms is None:
        return None
    wanted = 0
    for name in dict.fromkeys(names or ()):
        try:
            wanted |= bits_of([name])
        except KeyError:
            continue
    if not wanted:
        return None
    current = int(self_role_perms)
    return _AUTHORIZE_URL.format(client_id=client_id, permissions=current | wanted, guild_id=guild_id)


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


@dataclass(frozen=True)
class Verdict:
    """What ``evaluate`` found. Empty means the feature can run."""

    problems: tuple[Problem, ...] = ()
    warnings: tuple[Problem, ...] = ()

    @property
    def ok(self) -> bool:
        """True when nothing is refused (warnings do not count)."""
        return not self.problems

    def text(self) -> str:
        """The problems as one notice body, joined the way ``join_permission_problems``
        joins them, each text once."""
        return join_permission_problems(_unique(p.text for p in self.problems))

    def warning_text(self) -> str:
        """The warnings as one notice body, each text once."""
        return join_permission_problems(_unique(w.text for w in self.warnings))

    def missing(self, *, include_warnings: bool = False) -> list[str]:
        """Every permission name the problems (and optionally the warnings) are about."""
        found = [n for p in self.problems for n in p.missing]
        if include_warnings:
            found += [n for w in self.warnings for n in w.missing]
        return _unique(found)

    def missing_server(self, *, include_warnings: bool = False) -> list[str]:
        """The names a grant fixes (the bot lacks them server-wide)."""
        found = [n for p in self.problems for n in p.grant]
        if include_warnings:
            found += [n for w in self.warnings for n in w.grant]
        return _unique(found)

    def grant_url(self, client_id: Any, guild_id: Any, self_role_perms: Optional[int], *,
                  include_warnings: bool = False) -> Optional[str]:
        """The Grant permissions link for this verdict, or None when nothing in it is
        fixable by a grant or there is no client id."""
        return grant_url(client_id, guild_id, self_role_perms,
                         self.missing_server(include_warnings=include_warnings))

    @staticmethod
    def merge(*verdicts: "Verdict") -> "Verdict":
        """Several verdicts as one, each problem and warning text once, in order."""
        return _build([p for v in verdicts for p in v.problems],
                      [w for v in verdicts for w in v.warnings])


def _dedupe(items: Iterable[Problem]) -> tuple[Problem, ...]:
    seen: dict[str, Problem] = {}
    for item in items:
        seen.setdefault(item.text, item)
    return tuple(seen.values())


def _build(problems: Iterable[Problem], warnings: Iterable[Problem]) -> Verdict:
    return Verdict(problems=_dedupe(problems), warnings=_dedupe(warnings))


def _merge_channels(items: Iterable[Problem], text_for) -> list[Problem]:
    """Each channel's "missing permissions in <#channel>" problems as ONE problem, at the
    place of the first: its names are the first's, then every later one's extras, in
    order (the picker's own feature comes first, so its need leads). ``text_for(channel,
    missing)`` words the merged one, in the same shape as a single one. A channel with one
    problem keeps it as it was; every problem without a channel is untouched."""
    merged: list[Problem] = []
    at: dict[str, int] = {}
    for item in items:
        if item.channel is None:
            merged.append(item)
            continue
        key = str(item.channel)
        index = at.get(key)
        if index is None:
            at[key] = len(merged)
            merged.append(item)
            continue
        first = merged[index]
        missing = tuple(_unique([*first.missing, *item.missing]))
        if missing == first.missing:
            continue
        granted = set(first.grant) | set(item.grant)
        grant = tuple(n for n in missing if n in granted)
        scope: Scope = "server" if grant and len(grant) == len(missing) else "channel"
        merged[index] = Problem(text_for(first.channel, missing), missing, scope, bool(grant),
                                first.feature, first.setting, grant, channel=first.channel)
    return merged


# -- The rules ------------------------------------------------------------------------


def _lacking(perms: Optional[int], names: Iterable[str]) -> list[str]:
    """The names ``perms`` does not grant, in order (None perms: nothing, fail open)."""
    if perms is None:
        return []
    return [n for n in _unique(names) if not has(perms, n)]


def _server_rules(feature: Feature, facts: Facts, problems: list, warnings: list) -> None:
    server = facts.server_perms()
    missing = _lacking(server, feature.server)
    if missing:
        problems.append(Problem(server_permissions_text(missing), tuple(missing), "server",
                                True, feature.key, None))
    optional = _lacking(server, feature.optional_server)
    if optional:
        warnings.append(Problem(optional_server_text(optional), tuple(optional), "server",
                                True, feature.key, None))


def _channel_rules(feature: Feature, need: ChannelNeed, channel_id: str, facts: Facts,
                   problems: list, warnings: list, refuse_missing: bool = False) -> None:
    if facts.channel_known(channel_id) is False:
        if refuse_missing:
            problems.append(Problem(CHANNEL_GONE_TEXT, (), "channel", False, feature.key, need.setting))
        return
    perms = facts.channel_perms(channel_id)
    if perms is None:
        return
    server = facts.server_perms()

    def _problem(text: str, missing: list[str], refusal: Any = None) -> Problem:
        grant = tuple(n for n in missing if server is not None and not has(server, n))
        scope: Scope = "server" if grant and len(grant) == len(missing) else "channel"
        return Problem(text, tuple(missing), scope, bool(grant), feature.key, need.setting, grant,
                       channel=channel_id, refusal=refusal)

    missing = _lacking(perms, need.perms)
    if missing:
        problems.append(_problem(channel_permissions_text(channel_id, missing), missing,
                                 need.refusal))
    optional = _lacking(perms, need.optional)
    if optional:
        warnings.append(_problem(optional_channel_text(channel_id, optional), optional))


def _is_at_or_above_bot(role: RoleFacts, top_position: int, top: Optional[RoleFacts]) -> bool:
    """discord.py's ``role >= guild.me.top_role``: a higher position, or the same position
    and an id no greater than the top role's (Discord breaks a tie by id)."""
    if role.position != top_position:
        return role.position > top_position
    if top is None:
        return True
    try:
        return int(role.id) <= int(top.id)
    except (TypeError, ValueError):
        return True


def _assign_rules(feature: Feature, setting: Optional[str], role_id: str, facts: Facts,
                  problems: list, refuse_missing: bool = False) -> None:
    def _add(text: str, missing: tuple = (), scope: Scope = "role", grant: bool = False) -> None:
        problems.append(Problem(text, missing, scope, grant, feature.key, setting))

    if not facts.role_list_known():
        _add(ASSIGN_UNKNOWN_TEXT, scope="unknown")
        return
    role = facts.role(role_id)
    if role is None and not refuse_missing:
        return
    server = facts.server_perms()
    if server is None:
        _add(ASSIGN_UNKNOWN_TEXT, scope="unknown")
        return
    if not has(server, "manage_roles"):
        _add(MANAGE_ROLES_TEXT, ("manage_roles",), "server", True)
        return
    # A missing role is named after Manage Roles, the order ``permission_checks`` uses.
    if role is None:
        _add(ROLE_GONE_TEXT)
        return
    if role.is_default:
        _add(ASSIGN_EVERYONE_TEXT)
        return
    if role.managed:
        _add(assign_managed_text(role.name))
        return
    # The dangerous-role rule before the hierarchy (2026-12-21, B1): a role carrying
    # moderator powers that also sits above the bot must be answered "pick a role
    # without them", never "move the bot's role higher", which would let the bot hand
    # those powers out. It reads only the role's own bits, so it needs no hierarchy.
    labels = dangerous_role_labels(role.permissions)
    if labels:
        _add(dangerous_role_text(role.name, labels))
        return
    top_position = facts.bot_top_position()
    if top_position is None:
        _add(ASSIGN_UNKNOWN_TEXT, scope="unknown")
        return
    top = facts.bot_top_role()
    if _is_at_or_above_bot(role, top_position, top):
        _add(hierarchy_text(role.name, role.position, top.name if top is not None else None, top_position))


def _remove_rules(feature: Feature, setting: Optional[str], role_id: str, facts: Facts,
                  problems: list, refuse_missing: bool = False) -> None:
    """Can the bot take ``role_id`` away from a member (``role_use="remove"``, 2026-12-21,
    owner ruling; opt-in: only a caller passing "remove" reaches it).

    The assign rule's Discord checks in the assign rule's order: Manage Roles server-wide,
    then an integration-managed role, then the role's place against the bot's top role
    with the same tie-break (``_is_at_or_above_bot``). Never the dangerous-role rule
    (taking a role away gives nobody a power) and never a refusal of @everyone. A
    bot-ability check, so it fails OPEN: when the role list, the bot's server permissions
    or its place cannot be read there is no problem, the call goes ahead and the runtime
    guard records Discord's own refusal, as before this check existed.
    """
    def _add(text: str, missing: tuple = (), scope: Scope = "role", grant: bool = False) -> None:
        problems.append(Problem(text, missing, scope, grant, feature.key, setting))

    if not facts.role_list_known():
        return
    role = facts.role(role_id)
    if role is None and not refuse_missing:
        return
    if role is not None and role.is_default:
        return
    server = facts.server_perms()
    if server is None:
        return
    if not has(server, "manage_roles"):
        _add(MANAGE_ROLES_TEXT, ("manage_roles",), "server", True)
        return
    if role is None:
        _add(ROLE_GONE_TEXT)
        return
    if role.managed:
        _add(remove_managed_text(role.name))
        return
    top_position = facts.bot_top_position()
    if top_position is None:
        return
    top = facts.bot_top_role()
    if _is_at_or_above_bot(role, top_position, top):
        _add(hierarchy_text(role.name, role.position, top.name if top is not None else None, top_position))


def _access_rules(feature: Feature, setting: Optional[str], role_id: str, facts: Facts,
                  problems: list, refuse_missing: bool = False) -> None:
    def _add(text: str, scope: Scope = "role") -> None:
        problems.append(Problem(text, (), scope, False, feature.key, setting))

    if not facts.role_list_known():
        _add(ACCESS_UNKNOWN_TEXT, "unknown")
        return
    role = facts.role(role_id)
    if role is None:
        if refuse_missing:
            _add(ROLE_GONE_TEXT)
        return
    if role.is_default:
        _add(ACCESS_EVERYONE_TEXT)
    elif role.managed:
        _add(access_managed_text(role.name))


def _ping_rules(feature: Feature, setting: Optional[str], role_id: str,
                channel_ids: Sequence[str], facts: Facts, warnings: list) -> None:
    if not facts.role_list_known():
        return
    role = facts.role(role_id)
    if role is None or role.mentionable:
        return
    server = facts.server_perms()
    where = None
    readable = [
        (cid, facts.channel_perms(cid)) for cid in channel_ids
        if facts.channel_known(cid) is not False
    ]
    readable = [(cid, perms) for cid, perms in readable if perms is not None]
    if readable:
        lacking = [cid for cid, perms in readable if not has(perms, "mention_everyone")]
        if not lacking:
            return
        where = lacking[0]
    elif server is None or has(server, "mention_everyone"):
        return
    # No grant, so no Grant permissions button: Discord's link can only give Mention Everyone
    # server-wide, and the text recommends one channel's override (owner, 2026-12-29).
    warnings.append(Problem(
        ping_warning_text(role.name, where), ("mention_everyone",),
        "channel", False, feature.key, setting, (),
    ))


def _role_rules(feature: Feature, use: str, setting: Optional[str], role_id: str,
                ping_channels: Sequence[str], facts: Facts, problems: list, warnings: list,
                refuse_missing: bool = False) -> None:
    if use == "assign":
        _assign_rules(feature, setting, role_id, facts, problems, refuse_missing)
    elif use == "remove":
        _remove_rules(feature, setting, role_id, facts, problems, refuse_missing)
    elif use == "grant_access":
        _access_rules(feature, setting, role_id, facts, problems, refuse_missing)
    elif use == "ping":
        _ping_rules(feature, setting, role_id, ping_channels, facts, warnings)
    else:
        raise ValueError(f"unknown role use {use!r}")


def _first_channel_ids(feature: Feature, values: Mapping[str, Any]) -> list[str]:
    if not feature.channels:
        return []
    need = feature.channels[0]
    return read_ids(values.get(need.setting), need.ids)


def _feature_rules(feature: Feature, values: Mapping[str, Any], facts: Facts,
                   problems: list, warnings: list, refuse_missing: bool = False) -> None:
    _server_rules(feature, facts, problems, warnings)
    for need in feature.channels:
        for channel_id in read_ids(values.get(need.setting), need.ids):
            _channel_rules(feature, need, channel_id, facts, problems, warnings, refuse_missing)
    ping_channels = _first_channel_ids(feature, values)
    for need in feature.roles:
        for role_id in read_ids(values.get(need.setting), need.ids):
            _role_rules(feature, need.use, need.setting, role_id, ping_channels, facts,
                        problems, warnings, refuse_missing)


# -- Entry points ---------------------------------------------------------------------


def evaluate(manifest: Manifest, feature_key: str, values: Optional[Mapping[str, Any]],
             facts: Facts, *, include_requires: bool = True) -> Verdict:
    """Every problem and warning for one feature's settings in one server.

    Inputs:
        manifest:    The bot's manifest (validated once, on first use; an invalid one
                     raises ``ManifestError``).
        feature_key: The feature to check (``KeyError`` when the manifest has none).
        values:      dotted setting path -> stored (or about-to-be-saved) value. A path not
                     in it reads as unset.
        facts:       What Discord says about the server.
        include_requires: Also apply the needs of the features this one ``requires``
                     (followed recursively, each once; their own switches not consulted).

    A feature whose ``when`` switches are not all on yields an empty verdict: an off
    feature needs nothing. Problems come in this order: server needs, then each stored
    channel, then each stored role, for the feature and then each required feature; each
    text once.
    """
    problems, warnings = _collect_feature(manifest, feature_key, values, facts,
                                          include_requires=include_requires)
    return _build(problems, warnings)


def _collect_feature(manifest: Manifest, feature_key: str, values: Optional[Mapping[str, Any]],
                     facts: Facts, *, include_requires: bool = True,
                     refuse_missing: bool = False) -> tuple[list[Problem], list[Problem]]:
    """``evaluate``'s problems and warnings BEFORE the dedupe, so a caller that keeps only
    some of them (``evaluate_setting``) filters first: a problem of one setting is never
    dropped as a duplicate of another setting's problem with the same text."""
    manifest.ensure_valid()
    values = values or {}
    feature = manifest.feature(feature_key)
    problems: list[Problem] = []
    warnings: list[Problem] = []
    if not feature.is_on(values):
        return problems, warnings
    chain = manifest.chain(feature_key) if include_requires else [feature]
    for item in chain:
        _feature_rules(item, values, facts, problems, warnings, refuse_missing)
    return problems, warnings


def evaluate_switch_on(manifest: Manifest, feature_key: str,
                       old_values: Optional[Mapping[str, Any]],
                       new_values: Optional[Mapping[str, Any]], facts: Facts, *,
                       include_requires: bool = True, saved_as_warnings: bool = False) -> Verdict:
    """``evaluate`` only when this save switches the feature ON, else an empty verdict.

    The ``switch_on_validator`` rule: a feature already on, staying off, or being switched
    off is never refused, so an unrelated change is never blocked by an old problem.
    ``new_values`` holds what is being saved; it is laid over ``old_values`` (what is
    stored) for the check. A feature with no ``when`` switch is always on and so is never
    "being switched on": empty verdict. A manifest declaring ``saved_never_blocks``
    (round F2) keeps only the problems no saved setting causes (``_saved_cause``);
    ``saved_as_warnings`` hands those back as warnings instead of dropping them.
    """
    manifest.ensure_valid()
    old = dict(old_values or {})
    merged = dict(old)
    merged.update(new_values or {})
    feature = manifest.feature(feature_key)
    if not feature.when or not feature.is_on(merged) or feature.is_on(old):
        return Verdict()
    verdict = evaluate(manifest, feature_key, merged, facts, include_requires=include_requires)
    # Round F2 (2026-12-23): with ``saved_never_blocks`` only the needs of the switch going
    # on hold it back; what a saved setting causes is shown on its page once it is on.
    return without_saved_causes(manifest, switched_on_path(manifest, feature_key, old, merged),
                                feature_key, verdict, merged, as_warnings=saved_as_warnings)


def switched_on_path(manifest: Manifest, feature_key: str, old_values: Optional[Mapping[str, Any]],
                     new_values: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The switch whose going on starts ``feature_key`` in one save (round F2, 2026-12-23):
    the last of its ``when`` switches off in ``old_values`` and on in ``new_values``, else
    the first ``rechecked_by`` path that goes off to on, else None. The last, because a
    save that switches a master and its sub-switch on together switches the sub-switch on
    itself, which is judged on its own needs."""
    old = old_values or {}
    new = new_values or {}
    feature = manifest.feature(feature_key)
    flipped = [s.path for s in feature.when if s.is_on(new.get(s.path)) and not s.is_on(old.get(s.path))]
    if flipped:
        return flipped[-1]
    for path in feature.rechecked_by:
        switch = manifest.path_switch(path)
        if switch.is_on(new.get(path)) and not switch.is_on(old.get(path)):
            return path
    return None


def without_saved_causes(manifest: Manifest, path: Optional[str], feature_key: str,
                         verdict: Verdict, values: Optional[Mapping[str, Any]], *,
                         as_warnings: bool = False) -> Verdict:
    """``verdict`` (a check of the switch at ``path`` going on, for ``feature_key``) without
    what a saved setting causes, for a manifest declaring ``saved_never_blocks`` (round F2,
    2026-12-23); ``verdict`` unchanged otherwise, and when ``path`` is None. For a caller
    judging a ``rechecked_by`` feature whole (the dashboard's ``check_settings``).
    ``as_warnings``: what is left out is kept as warnings (``_without_saved_causes``)."""
    if path is None:
        return verdict
    return _without_saved_causes(manifest, path, manifest.feature(feature_key), verdict,
                                 dict(values or {}), as_warnings=as_warnings)


def evaluate_switch_path_on(manifest: Manifest, path: str,
                            old_values: Optional[Mapping[str, Any]], new_value: Any,
                            facts: Facts) -> Verdict:
    """The check of ONE switch going on that may start several features (2026-12-21,
    owner ruling: TheCodex's New Members Processing is one feature with extensions, and
    its switch starts Auto-Kick, Greeting Messages and the Whitelist System at once).

    Inputs:
        manifest:   The bot's manifest (validated once, on first use).
        path:       The dotted path of the switch being saved.
        old_values: dotted path -> stored value, for ``path`` and every setting of the
                    features it starts (``Manifest.switch_check_features``).
        new_value:  The value being saved at ``path`` (an option select's pick list is
                    read as its element).
        facts:      What Discord says about the server.

    Only off to on is checked (``evaluate_switch_on``'s rule): the switch read as
    ``Manifest.path_switch(path)``, against what is stored. Then the switch is judged
    exactly as readiness judges it before the press (``evaluate_switch_ready``, round E3,
    2026-12-22, owner rule "a switch is judged on its own needs even while its master is
    off"): every feature the switch starts is evaluated with ``path`` on; a feature whose
    OWN switch ``path`` is (the last of its ``when``) is judged with its earlier switches
    on too, so a sub-switch saved on while its master is off is refused for its own needs,
    as its readiness note said; every other feature keeps its other switches as stored,
    so one whose other switches are off needs nothing; a ``rechecked_by`` feature with no
    switch of its own is evaluated whole. The verdicts are merged in manifest order, each
    text once (``Verdict.merge``). An empty verdict otherwise. For a feature with one
    switch this is exactly the older check."""
    manifest.ensure_valid()
    switch = manifest.path_switch(path)
    old = dict(old_values or {})
    if not switch.is_on(new_value) or switch.is_on(old.get(path)):
        return Verdict()
    return evaluate_switch_ready(manifest, path, old, facts)


def switch_path_settings(manifest: Manifest, path: str) -> list[str]:
    """The dotted paths ``evaluate_switch_path_on`` reads for ``path``: the path itself,
    then every setting of the features it starts and what they require, each once, then
    (2026-12-21) every ``Required`` setting a switch at ``path`` needs, for
    ``evaluate_required``."""
    paths = [path]
    for key in manifest.switch_check_features(path):
        for item in manifest.chain(key):
            paths += item.settings()
    for feature in manifest.features.values():
        paths += [r.setting for r in feature.required if path in r.switches]
    return list(dict.fromkeys(paths))


# -- Readiness, locks and pending notes (2026-12-22, round E1) --------------------------


def evaluate_switch_ready(manifest: Manifest, path: str, values: Optional[Mapping[str, Any]],
                          facts: Facts) -> Verdict:
    """Whether the switch at ``path`` could be switched on NOW, judged before anyone presses
    it (2026-12-22, round E1, owner ruling: an active system that grays out a switch the bot
    cannot honour, with what is missing beside it).

    Inputs:
        manifest: The bot's manifest (validated once, on first use).
        path:     A switch path (``when`` switch or ``rechecked_by`` path).
        values:   dotted path -> stored value, for ``path`` and every setting of the
                  features it starts (``switch_path_settings`` lists them).
        facts:    What Discord says about the server.

    Judged "as if switched on" whatever is stored, with the same evaluation a switch going
    on gets (``evaluate``): every feature the switch starts
    (``Manifest.switch_check_features``) is evaluated with ``path`` on. A feature whose
    OWN switch ``path`` is (the last of its ``when``, the manifest convention) is judged
    with its earlier switches on too, so a sub-switch is judged on its own needs while its
    master switch is off (TheCodex's Auto-Kick on Kick Members while New Members Processing
    is off); for any other feature the other switches stay as stored, so a master switch
    needs only what its switched-on extensions need. Server-wide needs always count; a
    channel, category or role need counts only when its setting holds a value (an unset
    setting is not judged, as everywhere in the core).

    Permission needs only: a ``Required`` setting is not part of it (that stays the refusal
    at the press, ``evaluate_required``), since it is fixed on the same page by picking the
    setting, not by a grant. The verdicts are merged in manifest order, each text once.

    The press agrees with it (round E3, 2026-12-22): ``evaluate_switch_path_on`` is this
    judgement gated on off to on, so a switch whose readiness note says it cannot be
    switched on is refused at the press for the same reasons, and one that is ready is
    never refused for a permission.

    Round F2 (2026-12-23, owner ruling "a saved setting should never prevent enabling of a
    feature"): a manifest declaring ``saved_never_blocks`` judges only the switch's own
    needs; every problem ``switch_ready_causes`` would name a saved setting for is left
    out, so its causes are empty too."""
    return Verdict.merge(*(verdict for _key, verdict in _ready_parts(manifest, path, values, facts)))


def _ready_parts(manifest: Manifest, path: str, values: Optional[Mapping[str, Any]],
                 facts: Facts) -> list[tuple[str, Verdict]]:
    """``evaluate_switch_ready``'s verdict per feature the switch starts, before they are
    merged: ``(feature key, verdict)`` in manifest order."""
    manifest.ensure_valid()
    switch = manifest.path_switch(path)
    merged = dict(values or {})
    merged[path] = switch.on[0]
    parts: list[tuple[str, Verdict]] = []
    for key in manifest.switch_check_features(path):
        feature = manifest.feature(key)
        judged = merged
        if feature.when and feature.when[-1].path == path:
            judged = dict(merged)
            for own in feature.when:
                judged[own.path] = own.on[0]
        verdict = evaluate(manifest, key, judged, facts)
        parts.append((key, _without_saved_causes(manifest, path, feature, verdict, merged)))
    return parts


#: What the admin reads beside a switch that is not ready because of something already
#: saved (round E3, 2026-12-22, "no dead ends"): ``{label}`` names the saved setting.
READY_CAUSE_TEXTS = {
    "switch_off": "This comes from {label}, which is switched on: switch it off, or fix the "
                  "problem above.",
    "clear": "This comes from the {label} that is set: clear it, or fix the problem above.",
}


@dataclass(frozen=True)
class ReadyCause:
    """A saved setting that keeps a switch from being ready (``switch_ready_causes``):
    ``setting`` its dotted path, ``label`` what the admin knows it as, ``action``
    "switch_off" (a sub-switch that is on) or "clear" (a channel, role or text that is
    set). Either way out is always open while the feature is off: a lock never refuses a
    reduction (``evaluate_locks``)."""

    setting: str
    label: str
    action: str

    def text(self, *, bold: bool = True) -> str:
        """The sentence for the admin, the label in bold for the panel, plain for a page."""
        mark = "**" if bold else ""
        return READY_CAUSE_TEXTS[self.action].format(label=f"{mark}{self.label}{mark}")


def _need_label(manifest: Manifest, setting: str) -> str:
    """The label of the channel or role need reading ``setting``, else the setting path."""
    for feature in manifest.features.values():
        for need in (*feature.channels, *feature.roles):
            if need.setting == setting and getattr(need, "label", ""):
                return need.label
    return setting


def switch_ready_causes(manifest: Manifest, path: str, values: Optional[Mapping[str, Any]],
                        facts: Facts) -> list[ReadyCause]:
    """The SAVED settings that keep the switch at ``path`` from being ready (round E3,
    2026-12-22, "no dead ends": a master switch greyed out because of a setting saved
    earlier must say which setting, so the admin knows they may either grant what is
    missing or take that setting back, which a lock always allows).

    For each problem ``evaluate_switch_ready`` finds, per feature the switch starts:

    - a problem about a channel or role setting that holds a value: "clear" that setting
      (its need's label);
    - a server-wide problem of a feature whose own switch is another switch that is
      saved on (a sub-switch such as Auto-Kick New Accounts under New Members Processing):
      "switch_off" that switch (the feature's label);
    - a server-wide problem of a feature that is on while a setting is set
      (``Feature.on_while_set``): "clear" the first such setting that holds a value.

    A problem of the switch's own needs (its own server permissions) has no saved cause:
    only a grant fixes it. In order, each setting once. Empty when the switch is ready."""
    values = dict(values or {})
    causes: dict[str, ReadyCause] = {}
    for key, verdict in _ready_parts(manifest, path, values, facts):
        feature = manifest.feature(key)
        for problem in verdict.problems:
            cause = _saved_cause(manifest, path, feature, problem, values)
            if cause is not None:
                causes.setdefault(cause.setting, cause)
    return list(causes.values())


def _saved_cause(manifest: Manifest, path: str, feature: Feature, problem: Problem,
                 values: Mapping[str, Any]) -> Optional[ReadyCause]:
    """The saved setting behind one problem of ``feature`` when the switch at ``path`` goes
    on (``switch_ready_causes``' rule, one problem at a time), or None when only a grant
    fixes it (the switch's own needs)."""
    setting = problem.setting
    if setting and setting != path and has_value(values.get(setting)):
        return ReadyCause(setting, _need_label(manifest, setting), "clear")
    if setting:
        return None
    own = feature.when[-1] if feature.when else None
    if own is not None and own.path != path and own.is_on(values.get(own.path)):
        return ReadyCause(own.path, feature.label, "switch_off")
    for owner in feature.on_while_set:
        if has_value(values.get(owner)):
            return ReadyCause(owner, feature.label, "clear")
    return None


def _without_saved_causes(manifest: Manifest, path: str, feature: Feature, verdict: Verdict,
                          values: Mapping[str, Any], *, as_warnings: bool = False) -> Verdict:
    """``verdict`` without the problems and warnings a saved setting causes
    (``_saved_cause``), for a manifest declaring ``saved_never_blocks`` (round F2,
    2026-12-23); ``verdict`` itself otherwise. ``as_warnings``: the problems left out are
    kept as warnings instead (first), with every warning, so a save that switches the
    feature on can answer them (the dashboard's ``permission_warnings``)."""
    if not manifest.saved_never_blocks:
        return verdict
    keep = [p for p in verdict.problems if _saved_cause(manifest, path, feature, p, values) is None]
    if len(keep) == len(verdict.problems) and as_warnings:
        return verdict
    if as_warnings:
        dropped = [p for p in verdict.problems if p not in keep]
        return _build(keep, [*dropped, *verdict.warnings])
    warn = [w for w in verdict.warnings if _saved_cause(manifest, path, feature, w, values) is None]
    if len(keep) == len(verdict.problems) and len(warn) == len(verdict.warnings):
        return verdict
    return _build(keep, warn)


def switch_ready_settings(manifest: Manifest, path: str) -> list[str]:
    """The dotted paths ``evaluate_switch_ready`` reads for ``path``: the path itself, then
    every setting of the features it starts and what they require, each once."""
    paths = [path]
    for key in manifest.switch_check_features(path):
        for item in manifest.chain(key):
            paths += item.settings()
    return list(dict.fromkeys(paths))


def _empty(value: Any) -> bool:
    return value is None or value == "" or (isinstance(value, (list, tuple, dict, set)) and not value)


def _normalized(value: Any) -> Any:
    """``value`` in a form two reads of one setting compare equal in: empty values are
    None, a one-element list is its element (an option select's pick), ids are text
    (an int and its string are one id), lists keep their order, mappings their keys."""
    if isinstance(value, (list, tuple)) and len(value) == 1:
        value = value[0]
    if _empty(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, Mapping):
        out = {str(k): _normalized(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v is not None} or None
    if isinstance(value, (list, tuple, set)):
        return [_normalized(v) for v in value]
    return value


def setting_changed(before: Any, after: Any) -> bool:
    """True when a save changes a stored value (``_normalized`` forms differ): None, "",
    [] and {} are one "unset", an int and its string are one id."""
    return _normalized(before) != _normalized(after)


def active_locks(manifest: Manifest, values: Optional[Mapping[str, Any]]) -> list[SettingsLock]:
    """The ``SettingsLock``s in force: those whose master switch is off in ``values``
    (dotted path -> value; ``Manifest.lock_settings`` lists what to read). Empty for a
    manifest without ``locks``."""
    values = values or {}
    return [lock for lock in manifest.locks
            if not manifest.path_switch(lock.switch).is_on(values.get(lock.switch))]


def _cleared(value: Any) -> bool:
    """True when ``value`` holds nothing a setting could act on: None, False, a blank or
    whitespace string, or an empty list, tuple, set or dict (one whose members hold
    nothing, ``has_value``). A number is never "cleared": 0 is a value of its own."""
    if value is None or value is False:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, frozenset, Mapping)):
        return not has_value(value)
    return False


def is_reduction(before: Any, after: Any, switch: Optional[Switch] = None) -> bool:
    """True when saving ``after`` over ``before`` only takes something away (round E3,
    2026-12-22, owner rulings, "no dead ends"): a lock never refuses one, feature on or off.

    - ``switch`` given (the setting is an on/off switch, read as that ``Switch``): it was
      on and is saved off;
    - the setting is cleared (``after`` holds nothing: None, False, a blank string, an
      empty list or mapping);
    - entries are removed from a list (every id ``after`` keeps was in ``before``, and it
      keeps fewer);
    - entries of a mapping are cleared (every key ``after`` holds a value for was in
      ``before`` with that same value).

    Anything else that changes the value (a new id, other text, a number changed, a switch
    turned on) is not a reduction. Never raises."""
    try:
        if switch is not None and switch.is_on(before) and not switch.is_on(after):
            return True
        if _cleared(after):
            return True
        old, new = _normalized(before), _normalized(after)
        if isinstance(old, Mapping):
            return isinstance(new, Mapping) and all(
                k in old and old[k] == v for k, v in new.items())
        old_items = old if isinstance(old, list) else ([old] if old is not None else [])
        new_items = new if isinstance(new, list) else [new]
        if isinstance(old, list) or isinstance(new, list):
            return len(new_items) < len(old_items) and all(item in old_items for item in new_items)
        return False
    except Exception:
        return False


def _known_switch(manifest: Manifest, path: str) -> Optional[Switch]:
    """The ``Switch`` at ``path`` when some feature has a ``when`` switch there, else None
    (a plain setting, judged by ``is_reduction``'s other rules)."""
    for feature in manifest.features.values():
        for switch in feature.when:
            if switch.path == path:
                return switch
    return None


def locked_changes(manifest: Manifest, old_values: Optional[Mapping[str, Any]],
                   new_values: Optional[Mapping[str, Any]]) -> list[tuple[str, SettingsLock]]:
    """Every change a ``SettingsLock`` refuses in one save, ``(path, lock)`` in the order of
    ``new_values`` (round E3, 2026-12-22; ``evaluate_locks`` words them, a dashboard judges
    nothing further about them). The rules (owner rulings 2026-12-22):

    - A. A lock refuses SETTING or CHANGING a covered value while its master switch is off.
      It never refuses a REDUCTION (``is_reduction``: a sub-switch saved off, a setting
      cleared, entries taken out of a list or mapping), so a setting saved earlier can
      always be taken back and never holds the master switch hostage.
    - B. Only a save that leaves the master switch ON (switching it on, or keeping it on)
      may change its settings freely. A save that switches it OFF may carry reductions
      only, like any save while it is off.

    The master switch itself is never refused (a lock never covers its own switch)."""
    manifest.ensure_valid()
    if not manifest.locks:
        return []
    old = dict(old_values or {})
    new = dict(new_values or {})
    merged = dict(old)
    merged.update(new)
    found: list[tuple[str, SettingsLock]] = []
    for path, value in new.items():
        lock = manifest.lock_for(path)
        if lock is None:
            continue
        if manifest.path_switch(lock.switch).is_on(merged.get(lock.switch)):
            continue
        before = old.get(path)
        if not setting_changed(before, value):
            continue
        if is_reduction(before, value, _known_switch(manifest, path)):
            continue
        found.append((path, lock))
    return found


def evaluate_locks(manifest: Manifest, old_values: Optional[Mapping[str, Any]],
                   new_values: Optional[Mapping[str, Any]]) -> Verdict:
    """A save's changes to settings that are locked while their feature is off (2026-12-22,
    round E1, owner ruling "to edit a feature's settings, that feature needs to be on
    first"; round E3 the same day, "no dead ends").

    Inputs:
        old_values: dotted path -> stored value, for every lock's switch and every setting
                    the save may change.
        new_values: dotted path -> the value being saved, laid over ``old_values``. Only
                    the paths in it are judged.

    What is refused is ``locked_changes``: a covered setting set or changed while the save
    leaves the master switch off (rule A: a reduction is never refused; rule B: a save
    switching the master OFF carries reductions only, and only a save leaving it ON may
    change its settings). One problem per lock, its plain text
    (``SettingsLock.message(bold=False)``; the panel words its own with the label in
    bold), scope "setting", nothing to grant, ``setting`` the first path it refused. Empty
    for a manifest with no ``locks``, which is every bot that has not declared one."""
    problems: list[Problem] = []
    done: set[str] = set()
    for path, lock in locked_changes(manifest, old_values, new_values):
        if lock.switch in done:
            continue
        done.add(lock.switch)
        problems.append(Problem(lock.message(bold=False), (), "setting", False, "", path))
    return _build(problems, [])


def _pending_set(value: Any, ids: str) -> bool:
    """Whether a ``Pending`` setting holds something: ``has_value`` for "value" (an id, a
    text or an option all count, round E3, 2026-12-22), the ids read for "keys" and
    "values" (a mapping's keys or values)."""
    if ids == "value":
        return has_value(value)
    return bool(read_ids(value, ids))


def evaluate_pending(manifest: Manifest, feature_key: str,
                     values: Optional[Mapping[str, Any]]) -> list[Problem]:
    """What a switched-on feature still waits for (its ``Pending`` declarations, 2026-12-22,
    round E1): each one whose settings are ALL unset in ``values``, as a ``Problem`` with
    the declared text, scope "setting", nothing to grant, ``setting`` its first path. Empty
    while the feature is off, and for a feature declaring no ``pending``. A setting is set
    as ``_pending_set`` reads it: since round E3 a text or option setting with "value"
    reads set when it holds a value (``has_value``), where reading it as an id always
    read it unset."""
    manifest.ensure_valid()
    values = values or {}
    feature = manifest.feature(feature_key)
    if not feature.pending or not feature.is_on(values):
        return []
    found: list[Problem] = []
    for item in feature.pending:
        if any(_pending_set(values.get(p), item.ids) for p in item.settings):
            continue
        found.append(Problem(item.text, (), "setting", False, feature.key, item.settings[0]))
    return found


def evaluate_required(manifest: Manifest, old_values: Optional[Mapping[str, Any]],
                      new_values: Optional[Mapping[str, Any]]) -> Verdict:
    """The ``Required`` settings a switch going ON in this save needs and does not have
    (2026-12-21, owner ruling: an admin picks or creates the role a feature hands out).

    Inputs:
        manifest:   The bot's manifest (validated once, on first use).
        old_values: dotted path -> stored value: every switch the save may turn on and
                    every ``Required`` setting (``Feature.settings()`` lists them;
                    ``switch_path_settings`` too for one switch).
        new_values: dotted path -> the value being saved (an option select's pick list
                    is read as its element), laid over ``old_values``.

    For each feature, each ``Required`` whose switch goes from off (stored) to on (saved)
    and whose setting holds no id after the save is one problem: its declared text, else
    ``REQUIRED_TEXT``, naming nothing (scope "setting", nothing to grant). Whether the
    feature as a whole turns on does not matter: a switch that cannot work without the
    setting is refused at its own going on. A switch already on, staying off or going
    off is never refused. In manifest order, each text once. Empty for a manifest with no
    ``required`` declarations, which is every bot that has not declared one."""
    manifest.ensure_valid()
    old = dict(old_values or {})
    merged = dict(old)
    merged.update(new_values or {})
    problems: list[Problem] = []
    for feature in manifest.features.values():
        if not feature.required:
            continue
        switches = {s.path: s for s in feature.when}
        for item in feature.required:
            going_on = False
            for path in item.switches:
                switch = switches.get(path, Switch(path))
                if switch.is_on(merged.get(path)) and not switch.is_on(old.get(path)):
                    going_on = True
                    break
            if not going_on or read_ids(merged.get(item.setting), item.ids):
                continue
            text = (item.text or REQUIRED_TEXT).format(feature=feature.label, label=item.label)
            problems.append(Problem(text, (), "setting", False, feature.key, item.setting))
    return _build(problems, [])


@dataclass(frozen=True)
class RequiredClear:
    """A ``Required(clear_turns_off=True)`` setting cleared while its switch is on
    (``required_clears``): the save also switches ``switches`` off (2026-12-21)."""

    feature: str
    feature_label: str
    setting: str
    label: str
    switches: tuple[str, ...]

    def text(self, *, bold: bool = True) -> str:
        """What the admin is told (``REQUIRED_CLEARED_TEXT``): the names in bold for the
        panel, plain for a dashboard page."""
        mark = "**" if bold else ""
        return REQUIRED_CLEARED_TEXT.format(feature=f"{mark}{self.feature_label}{mark}",
                                            label=f"{mark}{self.label}{mark}")


def required_clear_settings(manifest: Manifest, setting: str) -> list[str]:
    """The dotted paths ``required_clears`` reads for a save of ``setting``: the setting,
    then the switches of every ``Required(clear_turns_off=True)`` on it, each once.
    Only ``setting`` when nothing declares one."""
    paths = [setting]
    for feature in manifest.features.values():
        for item in feature.required:
            if item.clear_turns_off and item.setting == setting:
                paths += list(item.switches)
    return list(dict.fromkeys(paths))


def required_clears(manifest: Manifest, old_values: Optional[Mapping[str, Any]],
                    new_values: Optional[Mapping[str, Any]]) -> list[RequiredClear]:
    """The switches a save must also turn off because it clears a setting they need
    (2026-12-21, owner ruling "clear it and turn the system off").

    Inputs:
        manifest:   The bot's manifest (validated once, on first use).
        old_values: dotted path -> stored value, for every ``Required`` setting and its
                    switches (``required_clear_settings`` lists them for one setting).
        new_values: dotted path -> the value being saved, laid over ``old_values``.

    For each ``Required`` declaring ``clear_turns_off``: when ``setting`` held an id as
    stored and holds none after the save, every one of its ``switches`` that is on as
    stored AND stays on after the save is listed to be switched off. A switch the same
    save turns on is left alone (``evaluate_required`` refuses that save), and so is one
    already off. In manifest order. Empty for a manifest with no such declaration, which
    is every bot that has not declared one."""
    manifest.ensure_valid()
    old = dict(old_values or {})
    merged = dict(old)
    merged.update(new_values or {})
    found: list[RequiredClear] = []
    for feature in manifest.features.values():
        switches = {s.path: s for s in feature.when}
        for item in feature.required:
            if not item.clear_turns_off:
                continue
            if not read_ids(old.get(item.setting), item.ids) or read_ids(merged.get(item.setting), item.ids):
                continue
            paths = tuple(
                path for path in item.switches
                if switches.get(path, Switch(path)).is_on(old.get(path))
                and switches.get(path, Switch(path)).is_on(merged.get(path))
            )
            if paths:
                found.append(RequiredClear(feature.key, feature.label, item.setting,
                                           item.label, paths))
    return found


def _reads_setting(manifest: Manifest, feature_key: str, setting: str) -> bool:
    """True when ``feature_key`` or a feature it requires reads ``setting``."""
    return any(setting in item.settings() for item in manifest.chain(feature_key))


def evaluate_setting(manifest: Manifest, setting: str, values: Optional[Mapping[str, Any]],
                     facts: Facts, *, feature_key: Optional[str] = None,
                     refuse_missing: bool = False) -> Verdict:
    """The problems and warnings of ONE setting being saved (a channel or role picker).

    Inputs:
        manifest:    The bot's manifest (validated once, on first use).
        setting:     The dotted path being saved.
        values:      dotted setting path -> stored value, with the value about to be saved
                     at ``setting`` laid over it.
        facts:       What Discord says about the server.
        feature_key: The feature the picker belongs to (``KeyError`` when the manifest has
                     none), or None.
        refuse_missing: True refuses a picked channel or role that no longer exists
                     (``CHANNEL_GONE_TEXT`` / ``ROLE_GONE_TEXT``; an assigned role is
                     named after a missing Manage Roles, as ``permission_checks`` does).
                     For the admin panel, which reads Discord's own cache. False (the
                     default) skips a missing id, as ``evaluate`` does: a dashboard's
                     cache can lag, and it keeps its own foreign-id checks.

    Collected, keeping only what is about ``setting``:
    - ``feature_key``'s chain evaluated with its OWN ``when`` switches treated as on (laid
      over ``values``; a required feature's switches are never consulted). An unusable
      pick is refused at once whatever the feature's switch says, as a panel picker's own
      declared permissions and a dashboard's changed-values check do; Enable then has
      nothing left to find.
    - every other feature that reads ``setting`` (itself or through what it requires) and
      IS on by ``values``, evaluated as ``evaluate`` does. A need that applies only while
      another switch is on (Manage Threads on an announcement channel while Auto-Delete
      Threads is on) therefore applies only then.
    Problems are kept by setting BEFORE they are deduplicated, so this setting's problem
    is never lost to another setting's problem with the same text (two role pickers both
    refused for Manage Roles). Each text once. ``evaluate`` and ``evaluate_switch_on``
    are unchanged by this.
    One channel is said once (2026-12-20): when several features each find permissions
    missing in the SAME picked channel, they become one "missing permissions in
    <#channel>" paragraph naming the union, the picker's own feature's need first and
    then the others' extras (``_merge_channels``); the optional warnings likewise.
    A need's own words (2026-12-21, ``ChannelNeed.refusal``): a problem found by a need
    that declares a ``Refusal`` is said in its declared text, carrying its declared
    ``title``. Every problem is listed at once (owner ruling 2026-12-21, R1): the
    setting's other problems first, then each declared refusal (the older bot-owned
    checks' order), naming only what the other paragraphs do not already name for that
    channel. A ``runtime_only`` feature is never one of the "other features" checked
    here.
    """
    manifest.ensure_valid()
    values = dict(values or {})
    problems: list[Problem] = []
    warnings: list[Problem] = []

    def _collect(found: tuple[list[Problem], list[Problem]]) -> None:
        problems.extend(p for p in found[0] if p.setting == setting)
        warnings.extend(w for w in found[1] if w.setting == setting)

    if feature_key is not None:
        own = manifest.feature(feature_key)
        forced = dict(values)
        for switch in own.when:
            if not switch.is_on(forced.get(switch.path)):
                forced[switch.path] = switch.on[0]
        _collect(_collect_feature(manifest, feature_key, forced, facts,
                                  refuse_missing=refuse_missing))

    for key, feature in manifest.features.items():
        if key == feature_key or feature.runtime_only or not _reads_setting(manifest, key, setting):
            continue
        if not feature.is_on(values):
            continue
        _collect(_collect_feature(manifest, key, values, facts, refuse_missing=refuse_missing))
    plain = [p for p in problems if p.refusal is None]
    kept = _merge_channels(plain, channel_permissions_text)
    # Every problem at once (2026-12-21, owner ruling R1): a need's own words are said
    # AFTER the setting's other problems, never instead of them, and never dropped for
    # them. A name a plain paragraph already says for the same channel is not said twice.
    said = {(str(p.channel), n) for p in kept if p.channel is not None for n in p.missing}
    for problem in problems:
        if problem.refusal is None:
            continue
        left = tuple(n for n in problem.missing if (str(problem.channel), n) not in said)
        if problem.missing and not left:
            continue
        if left != problem.missing:
            grant = tuple(n for n in left if n in problem.grant)
            scope: Scope = "server" if grant and len(grant) == len(left) else "channel"
            problem = Problem(problem.text, left, scope, bool(grant), problem.feature,
                              problem.setting, grant, channel=problem.channel,
                              refusal=problem.refusal)
        kept.append(_declared_refusal(manifest, problem))
    return _build(kept, _merge_channels(warnings, optional_channel_text))


def refusal_text(refusal: Any, channel_id: Any, missing: Sequence[str], feature_label: str) -> str:
    """A ``manifest.Refusal``'s text for one channel: ``{channel}`` is the mention,
    ``{permissions}`` the missing names in bold in the channel settings' wording,
    ``{feature}`` the feature's label."""
    return refusal.text.format(channel=f"<#{channel_id}>",
                               permissions=_bold_list(missing, "channel"),
                               feature=feature_label)


def _declared_refusal(manifest: Manifest, problem: Problem) -> Problem:
    """``problem`` worded by its need's ``Refusal`` (``evaluate_setting``, 2026-12-21):
    the same names, grant and scope, the declared text, and the declared title."""
    label = manifest.feature(problem.feature).label
    return Problem(
        refusal_text(problem.refusal, problem.channel, problem.missing, label),
        problem.missing, problem.scope, problem.fixable_by_grant, problem.feature,
        problem.setting, problem.grant, channel=problem.channel, refusal=problem.refusal,
        title=problem.refusal.title or None,
    )


def evaluate_action(manifest: Manifest, feature_key: str, facts: Facts, *,
                    channel_id: Any = None, channel_setting: Optional[str] = None,
                    role_id: Any = None, role_use: str = "assign",
                    include_requires: bool = True) -> Verdict:
    """The check before ONE Discord call a feature is about to make (the runtime guard).

    Checks the feature's server needs (and its required features' when
    ``include_requires``), then ``channel_id`` against the permissions of one of the
    feature's channel needs (the one stored at ``channel_setting``, else the first one in
    the chain; no channel need means no channel check), then ``role_id`` as a role used for
    ``role_use``. The feature's switches are not consulted: the call is happening.

    ``role_use`` is a manifest role use ("assign", "ping", "grant_access") or "remove"
    (2026-12-21): the bot is about to take ``role_id`` away from a member. "remove" checks
    Manage Roles, an integration-managed role and the role's place against the bot's top
    role, never the dangerous-role rule and never @everyone, and fails open when the
    server cannot be read (``_remove_rules``). It is a runtime check only, not a manifest
    role use (no ``RoleNeed`` declares it), so its problems carry no setting.

    When a server need of the chain already reports Manage Roles missing, an "assign" or
    "remove" role check adds no second Manage Roles problem (``MANAGE_ROLES_TEXT``,
    2026-12-21): the verdict says it once.
    """
    manifest.ensure_valid()
    chain = manifest.chain(feature_key) if include_requires else [manifest.feature(feature_key)]
    problems: list[Problem] = []
    warnings: list[Problem] = []
    for item in chain:
        _server_rules(item, facts, problems, warnings)
    server_problems = list(problems)

    channel = read_ids(channel_id) if channel_id is not None else []
    if channel:
        owner, need = _pick_channel_need(chain, channel_setting)
        if need is not None:
            _channel_rules(owner, need, channel[0], facts, problems, warnings)

    role = read_ids(role_id) if role_id is not None else []
    if role:
        setting = _role_setting(chain, role_use)
        role_problems: list[Problem] = []
        _role_rules(chain[0], role_use, setting, role[0], channel, facts, role_problems, warnings)
        # One Manage Roles problem only (2026-12-21, owner ruling): when a server need
        # already says Manage Roles is missing, the role rule's MANAGE_ROLES_TEXT would
        # say the same thing again as a second paragraph.
        if any("manage_roles" in p.missing for p in server_problems):
            role_problems = [p for p in role_problems if p.text != MANAGE_ROLES_TEXT]
        problems.extend(role_problems)
    return _build(problems, warnings)


def _pick_channel_need(chain: Sequence[Feature], setting: Optional[str]
                       ) -> tuple[Feature, Optional[ChannelNeed]]:
    for feature in chain:
        for need in feature.channels:
            if setting is None or need.setting == setting:
                return feature, need
    if setting is not None:
        raise KeyError(f"no channel need stored at {setting!r} in feature {chain[0].key!r}")
    return chain[0], None


def _role_setting(chain: Sequence[Feature], use: str) -> Optional[str]:
    for feature in chain:
        for need in feature.roles:
            if need.use == use:
                return need.setting
    return None


def declared_permissions(manifest: Manifest, feature_key: str, *,
                         channel_setting: Optional[str] = None,
                         include_requires: bool = True,
                         role_call: bool = False) -> list[str]:
    """What a feature declares for one call: its server permissions plus one channel
    need's permissions (``channel_setting``, else the first). For naming what a refused
    call (``Forbidden``) was probably missing when nothing could be detected.

    ``role_call`` (2026-12-21, owner ruling): the call gives or takes a role, which
    Discord always gates on Manage Roles, so "manage_roles" is named too (last, once). A
    role feature that declares no server or channel permission then still names one."""
    manifest.ensure_valid()
    chain = manifest.chain(feature_key) if include_requires else [manifest.feature(feature_key)]
    names = [n for item in chain for n in item.server]
    _owner, need = _pick_channel_need(chain, channel_setting)
    if need is not None:
        names += list(need.perms)
    if role_call:
        names.append("manage_roles")
    return _unique(names)
