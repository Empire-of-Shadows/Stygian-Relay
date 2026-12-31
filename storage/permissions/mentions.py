# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""Which mentions in a member-written message may notify somebody (2026-12-28).

A bot that posts text a member wrote speaks with the BOT's permissions, so without a
decision of its own a member could ping people, roles or a whole server through it. This
module is that decision and nothing else: text in, ids out. No discord import, no database,
no settings, so a dashboard can import it too. Opt-in: inert until a bot calls it.

    rights = MentionRights(author_id=user.id, guild_id=guild.id,
                           users_and_roles=<is an admin>, everyone=<holds Mention Everyone>)
    decision = decide_mentions([text, ...], rights)

The caller establishes the rights (what "admin" means is the bot's own rule) and turns the
decision into Discord's ``allowed_mentions``: always the explicit id lists, never "all users".
Everything fails closed: a right not given is a right not held, and with no rights at all
nobody is notified.

A server's own rules (2026-12-29) are four more fields, all empty by default, which leaves
every decision as it was. The caller works out which rules cover this author and hands over
the ids:

    MentionRights(..., may_ping_users=[...], may_ping_roles=[...],
                  never_users=[...], never_roles=[...])

Every id means exactly who it names: a role is that role, not its members, and a member is
that member, not their roles. A later rule is again a new field whose default changes nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Optional, Union

#: Discord takes at most this many ids in each of ``users`` and ``roles``, and refuses the
#: whole message above it.
MAX_MENTION_IDS = 100

#: The largest id Discord can have given out. A longer number would make Discord refuse the
#: message, so it is never sent as an id.
_MAX_ID = 2 ** 63 - 1

_MENTION = re.compile(r"<@(?P<kind>[!&]?)(?P<id>[0-9]{1,20})>|@(?P<all>everyone|here)")


@dataclass(frozen=True)
class MentionRights:
    """What the caller has established about the member who wrote the text.

    ``users_and_roles``: they may notify other members and roles.
    ``everyone``: they may notify @everyone and @here. It counts only together with
    ``users_and_roles``: somebody who may not ping one other member may not ping them all.
    ``guild_id``: the server the message goes to. Its @everyone role carries the same id, so
    a role mention of it is never sent as a role that may be pinged.
    A flag counts only when it is exactly True.

    ``may_ping_users`` / ``may_ping_roles``: the ids this author may also notify, with or
    without ``users_and_roles``. They never grant @everyone or @here, not even through the
    server's @everyone role id, and ``may_ping_roles`` counts only while ``guild_id`` is
    known, since without it that role cannot be told apart.
    ``never_users`` / ``never_roles``: the ids nobody may notify. They win over everything:
    the author's own mention, the lists above, ``users_and_roles`` and ``everyone``. The
    server's @everyone role id among ``never_roles`` blocks @everyone and @here (so does any
    never role while ``guild_id`` is unknown). A never role or member is still reached by an
    @everyone that is allowed: Discord offers no exception to it.

    An id is a whole number or its digits as text; anything else in a list is junk. Junk in
    an allowed list grants nothing. Junk in a never list names nobody, so it blocks nobody,
    and every readable id beside it still counts. A never value that is no list at all (None,
    a bare id, a mapping, a generator, which could be read only once) means the rules could not be read:
    nobody of that kind is notified, and for ``never_roles`` no @everyone or @here either. An allowed one grants nothing.
    """

    author_id: Union[int, str, None] = None
    guild_id: Union[int, str, None] = None
    users_and_roles: bool = False
    everyone: bool = False
    may_ping_users: Iterable[Union[int, str]] = ()
    may_ping_roles: Iterable[Union[int, str]] = ()
    never_users: Iterable[Union[int, str]] = ()
    never_roles: Iterable[Union[int, str]] = ()


@dataclass(frozen=True)
class MentionDecision:
    """``user_ids`` and ``role_ids`` (each at most ``MAX_MENTION_IDS``, no id twice) and
    ``everyone`` are what may notify; ``quiet`` is every other mention in the text, as
    Discord writes it (``<@1>``, ``<@&2>``, ``@everyone``), once each, in reading order."""

    user_ids: tuple[int, ...] = ()
    role_ids: tuple[int, ...] = ()
    everyone: bool = False
    quiet: tuple[str, ...] = ()


def _found(texts: Union[str, Iterable[str]]) -> list[tuple[str, str, int]]:
    """``(mention, kind, id)`` for each different mention, in reading order. ``kind`` is
    ``user``, ``role`` or ``everyone`` (id 0). ``<@!1>`` is the older form of ``<@1>``."""
    found: dict[str, tuple[str, str, int]] = {}
    for text in ([texts] if isinstance(texts, str) else texts):
        for match in _MENTION.finditer(text or ""):
            if match["all"]:
                item = (f"@{match['all']}", "everyone", 0)
            elif match["kind"] == "&":
                item = (f"<@&{int(match['id'])}>", "role", int(match["id"]))
            else:
                item = (f"<@{int(match['id'])}>", "user", int(match["id"]))
            found.setdefault(item[0], item)
    return list(found.values())


def mentions_in(texts: Union[str, Iterable[str]]) -> tuple[str, ...]:
    """Every different mention in the text(s), in reading order, whoever may ping it."""
    return tuple(mention for mention, _kind, _id in _found(texts))


def _as_id(value) -> Optional[int]:
    """An id given as a number or as text; None when it is neither."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _listed_ids(values) -> Optional[frozenset[int]]:
    """The ids in a list of a server's rules, junk left out; None when it is no list. Stricter
    than ``_as_id``: a float has lost digits of a Discord id and True is not one."""
    if isinstance(values, (str, bytes, Mapping, Iterator)) or not isinstance(values, Iterable):
        return None
    ids = set()
    for value in values:
        if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
            # Longer than any id, and Python refuses to read thousands of digits.
            value = int(value) if len(value.strip()) <= 20 else 0
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= _MAX_ID:
            ids.add(value)
    return frozenset(ids)


def decide_mentions(texts: Union[str, Iterable[str]], rights: MentionRights) -> MentionDecision:
    """Who the text(s) of ONE message may notify, and which mentions will not notify."""
    author = _as_id(rights.author_id)
    everyone_role = _as_id(rights.guild_id)
    # The rules below need a real server id: read as strictly as a listed one.
    server = next(iter(_listed_ids([rights.guild_id]) or ()), None)
    others = rights.users_and_roles is True
    may_users = _listed_ids(rights.may_ping_users) or frozenset()
    may_roles = _listed_ids(rights.may_ping_roles) or frozenset()
    if server is None:
        may_roles = frozenset()
    never_users = _listed_ids(rights.never_users)
    never_roles = _listed_ids(rights.never_roles)
    never_everyone = never_roles is None or (
        bool(never_roles) and (server is None or server in never_roles))
    all_of_them = others and rights.everyone is True and not never_everyone

    users: list[int] = []
    roles: list[int] = []
    everyone = False
    quiet: list[str] = []
    for mention, kind, target in _found(texts):
        if kind == "everyone":
            allowed = all_of_them
            everyone = everyone or allowed
        elif not 0 < target <= _MAX_ID:
            allowed = False
        elif kind == "user":
            allowed = ((others or target == author or target in may_users)
                       and never_users is not None and target not in never_users
                       and len(users) < MAX_MENTION_IDS)
            if allowed:
                users.append(target)
        else:
            allowed = ((others or target in may_roles) and target != everyone_role
                       and never_roles is not None and target not in never_roles
                       and len(roles) < MAX_MENTION_IDS)
            if allowed:
                roles.append(target)
        if not allowed:
            quiet.append(mention)
    return MentionDecision(tuple(users), tuple(roles), everyone, tuple(quiet))


__all__ = ["MAX_MENTION_IDS", "MentionDecision", "MentionRights", "decide_mentions", "mentions_in"]
