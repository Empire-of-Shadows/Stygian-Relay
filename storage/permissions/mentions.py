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

A later rule (roles or members never to ping, a list of roles somebody may ping) is a new
``MentionRights`` field whose default changes nothing, so no caller has to change for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional, Union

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
    """

    author_id: Union[int, str, None] = None
    guild_id: Union[int, str, None] = None
    users_and_roles: bool = False
    everyone: bool = False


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


def decide_mentions(texts: Union[str, Iterable[str]], rights: MentionRights) -> MentionDecision:
    """Who the text(s) of ONE message may notify, and which mentions will not notify."""
    author = _as_id(rights.author_id)
    everyone_role = _as_id(rights.guild_id)
    others = rights.users_and_roles is True
    all_of_them = others and rights.everyone is True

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
            allowed = (others or target == author) and len(users) < MAX_MENTION_IDS
            if allowed:
                users.append(target)
        else:
            allowed = others and target != everyone_role and len(roles) < MAX_MENTION_IDS
            if allowed:
                roles.append(target)
        if not allowed:
            quiet.append(mention)
    return MentionDecision(tuple(users), tuple(roles), everyone, tuple(quiet))


__all__ = ["MAX_MENTION_IDS", "MentionDecision", "MentionRights", "decide_mentions", "mentions_in"]
