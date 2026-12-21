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
from .manifest import ChannelNeed, Feature, Manifest, RoleNeed, read_ids

Scope = Literal["server", "channel", "role", "unknown"]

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
    """The warning for a role the bot pings but whose ping Discord would drop: it offers
    both fixes, granting Mention Everyone or making the role mentionable."""
    where = f" in <#{channel_id}>" if channel_id is not None else ""
    label = display("mention_everyone", "channel" if channel_id is not None else "server")
    return (
        f"**@{escape_markdown(role_name)}** will not be pinged: it is not mentionable, and the bot "
        f"is missing the **{label}** permission{where}.\n\n"
        f"Grant the bot {label}, or make the role mentionable in "
        f"Server Settings > Roles (switch on **Allow anyone to @mention this role**)."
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
    """

    text: str
    missing: tuple[str, ...]
    scope: Scope
    fixable_by_grant: bool
    feature: str
    setting: Optional[str] = None
    grant: tuple[str, ...] = ()
    channel: Any = field(default=None, compare=False, repr=False)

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

    def _problem(text: str, missing: list[str]) -> Problem:
        grant = tuple(n for n in missing if server is not None and not has(server, n))
        scope: Scope = "server" if grant and len(grant) == len(missing) else "channel"
        return Problem(text, tuple(missing), scope, bool(grant), feature.key, need.setting, grant,
                       channel=channel_id)

    missing = _lacking(perms, need.perms)
    if missing:
        problems.append(_problem(channel_permissions_text(channel_id, missing), missing))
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
    top_position = facts.bot_top_position()
    if top_position is None:
        _add(ASSIGN_UNKNOWN_TEXT, scope="unknown")
        return
    top = facts.bot_top_role()
    if _is_at_or_above_bot(role, top_position, top):
        _add(hierarchy_text(role.name, role.position, top.name if top is not None else None, top_position))
        return
    labels = dangerous_role_labels(role.permissions)
    if labels:
        _add(dangerous_role_text(role.name, labels))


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
    grant = ("mention_everyone",) if server is not None and not has(server, "mention_everyone") else ()
    warnings.append(Problem(
        ping_warning_text(role.name, where), ("mention_everyone",),
        "server" if grant else "channel", bool(grant), feature.key, setting, grant,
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
                       include_requires: bool = True) -> Verdict:
    """``evaluate`` only when this save switches the feature ON, else an empty verdict.

    The ``switch_on_validator`` rule: a feature already on, staying off, or being switched
    off is never refused, so an unrelated change is never blocked by an old problem.
    ``new_values`` holds what is being saved; it is laid over ``old_values`` (what is
    stored) for the check. A feature with no ``when`` switch is always on and so is never
    "being switched on": empty verdict.
    """
    manifest.ensure_valid()
    old = dict(old_values or {})
    merged = dict(old)
    merged.update(new_values or {})
    feature = manifest.feature(feature_key)
    if not feature.when or not feature.is_on(merged) or feature.is_on(old):
        return Verdict()
    return evaluate(manifest, feature_key, merged, facts, include_requires=include_requires)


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
        if key == feature_key or not _reads_setting(manifest, key, setting):
            continue
        if not feature.is_on(values):
            continue
        _collect(_collect_feature(manifest, key, values, facts, refuse_missing=refuse_missing))
    return _build(_merge_channels(problems, channel_permissions_text),
                  _merge_channels(warnings, optional_channel_text))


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
