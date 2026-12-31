"""What the bot may do in a rule's two channels, and the rules' open permission failures.

The needs come from the bot's permission manifest (``storage/settings/permissions.py``),
read through the dashboard engine, so the dashboard, the Discord panel and the running bot
always ask for the same things.

A rule's destination may be in another server. Each side is judged by the permissions the bot
holds in the server that channel is in. A Grant permissions link is only ever offered for the
rule's own server: the person reading it manages that one, not necessarily the other.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Iterable

from fastapi import HTTPException

from dashboard import db
from dashboard._engine import permissions as perm
from dashboard._engine.discord_cache import discord_cache
from storage.permissions import PermissionIncidents, Verdict, evaluate_action
from storage.permissions.evaluate import escape_markdown
from storage.settings.permissions import (
    DESTINATION_CHANNEL,
    FORWARDING_DESTINATION,
    FORWARDING_SOURCE,
    MANIFEST,
    RULE_DESTINATION,
    RULE_FAILURE_FEATURES,
    RULE_SOURCE,
    SOURCE_CHANNEL,
)

logger = logging.getLogger(__name__)

REFUSED_MESSAGE = "The rule was not saved. The bot is missing permissions it needs."
CANNOT_RUN_MESSAGE = "The rule is on, but it cannot forward until this is fixed."
GONE_MESSAGE = ("The rule is on, but it cannot forward because a channel it uses was deleted. "
                "Edit the rule and pick another channel.")
LINKS_MESSAGE = "The rule is on, but messages with links may be copied without their preview."
POORER_MESSAGE = "The rule is on, but its copies will not be complete."

_LABELS = {SOURCE_CHANNEL: "Channel to watch", DESTINATION_CHANNEL: "Destination channel"}


async def _elsewhere(verdict: Verdict, guild_id: str, channel_id: str) -> Verdict:
    """The verdict on a channel of another server, for a reader who may not manage it: the
    channel by name (its mention would mean nothing here) and nothing to grant."""
    try:
        listed = await discord_cache.guild_channels_raw(guild_id)
    except Exception as exc:
        logger.warning("Channel list unreadable for a permission text (%s)", type(exc).__name__)
        listed = []
    name = next((c.get("name") for c in listed or [] if str(c.get("id")) == channel_id), None)
    where = f"#{escape_markdown(str(name))}" if name else "the destination channel"

    def _reword(problem):
        text = problem.text.replace(f"<#{channel_id}>", f"{where} (in the other server)")
        return replace(problem, text=text, fixable_by_grant=False, grant=())

    return Verdict(problems=tuple(_reword(p) for p in verdict.problems),
                   warnings=tuple(_reword(w) for w in verdict.warnings))


async def _judge(guild_id: str, source: tuple | None, destination: tuple | None):
    """``(own, other, facts)``: what is wrong in the rule's own server, what is wrong in the
    destination's when that is another one, and the facts of the rule's own. ``source`` is
    ``(feature, channel id)``, ``destination`` ``(feature, channel id, server id)``."""
    gid = str(guild_id)
    facts = await perm.dashboard_facts(gid, need_roles=False)
    own: list[Verdict] = []
    other = Verdict()
    if source is not None:
        feature, channel_id = source
        own.append(evaluate_action(MANIFEST, feature.key, facts, channel_id=str(channel_id)))
    if destination is not None:
        feature, channel_id, dgid = destination
        if str(dgid) == gid:
            own.append(evaluate_action(MANIFEST, feature.key, facts, channel_id=str(channel_id)))
        else:
            there = await perm.dashboard_facts(str(dgid), need_roles=False)
            other = await _elsewhere(
                evaluate_action(MANIFEST, feature.key, there, channel_id=str(channel_id)),
                str(dgid), str(channel_id),
            )
    return Verdict.merge(*own), other, facts


async def _detail(guild_id: str, own: Verdict, other: Verdict, facts, message: str) -> dict:
    """The engine's detail over both servers, each entry headed with its side of the rule."""
    detail = await perm.detail_for(own, guild_id, facts=facts, message=message)
    there = perm.permission_problem_detail(other, guild_id=guild_id, client_id=None,
                                           self_role_perms=None)
    for part in ("problems", "warnings"):
        detail[part] += there[part]
        for item in detail[part]:
            label = _LABELS.get(item["setting"])
            if label:
                item["label"] = label
    return detail


async def refuse_unusable_channels(guild_id: str, *, source_id: Any = None, destination_id: Any = None,
                                   destination_guild_id: Any = None) -> None:
    """Refuse a new or changed channel the bot cannot fully use, both sides in one 422. A side
    left out (None) is not judged. Permissions that cannot be read refuse nothing."""
    if source_id is None and destination_id is None:
        return
    own, other, facts = await _judge(
        guild_id,
        None if source_id is None else (RULE_SOURCE, source_id),
        None if destination_id is None else (RULE_DESTINATION, destination_id, destination_guild_id),
    )
    if own.ok and other.ok:
        return
    raise HTTPException(status_code=422,
                        detail=await _detail(guild_id, own, other, facts, REFUSED_MESSAGE))


async def _allows_inbound(server_id: str, guild_id: str) -> bool:
    """Whether another server still lets this one's rules post in it."""
    doc = await db.guild_settings().find_one({"guild_id": server_id}, {"inbound_allowed_guilds": 1})
    return str(guild_id) in {str(g) for g in (doc or {}).get("inbound_allowed_guilds") or []}


async def _is_deleted(server_id: str, channel_id: str) -> bool:
    """True only when Discord's own channel list, read again just now, lacks the channel. A
    list that could not be read proves nothing."""
    def _missing(listed) -> bool:
        return bool(listed) and all(str(c.get("id")) != channel_id for c in listed)

    if not _missing(await discord_cache.guild_channels_raw(server_id)):
        return False
    discord_cache.invalidate_guild(server_id)  # it may be newer than the cached list
    return _missing(await discord_cache.guild_channels_raw(server_id))


async def _deleted_channels(guild_id: str, source: Any, dest: Any, there: str | None) -> Verdict:
    """The rule's channels that no longer exist, one problem each. ``there`` is None for an old
    rule that never stored its destination's server: a channel this server lacks may simply be
    in another one, so nothing is said about it. The permission checks skip
    such a channel, so without this a rule resumed on one looked fine."""
    problems = []
    if source and await _is_deleted(str(guild_id), str(source)):
        problems.append(perm.own_problem("The channel this rule watches was deleted in Discord.",
                                         setting=SOURCE_CHANNEL))
    if dest and there and await _is_deleted(there, str(dest)):
        where = "" if there == str(guild_id) else " (in the other server)"
        problems.append(perm.own_problem(
            f"The channel this rule copies into{where} was deleted in Discord.",
            setting=DESTINATION_CHANNEL))
    return Verdict(problems=tuple(problems))


async def running_rule_warnings(guild_id: str, rule: dict | None) -> dict | None:
    """What a rule that was just switched on still lacks, or None. It never refuses, and a
    failure to check says nothing: the rule is already on."""
    if not rule:
        return None
    source, dest = rule.get("source_channel_id"), rule.get("destination_channel_id")
    try:
        there = str(rule.get("destination_guild_id") or guild_id)
        if dest and there != str(guild_id) and not await _allows_inbound(there, guild_id):
            dest = None  # that server withdrew its consent: nothing about it is said here
        own, other, facts = await _judge(
            guild_id,
            (FORWARDING_SOURCE, source) if source else None,
            (FORWARDING_DESTINATION, dest, there) if dest else None,
        )
        gone = await _deleted_channels(guild_id, source, dest,
                                       there if rule.get("destination_guild_id") else None)
        own = Verdict.merge(gone, own)
        if not (own.problems or own.warnings or other.problems or other.warnings):
            return None
        problems = own.problems + other.problems
        if gone.problems:
            message = GONE_MESSAGE
        elif not problems:
            message = POORER_MESSAGE
        elif all(p.setting == SOURCE_CHANNEL and set(p.missing) == {"read_message_history"}
                 for p in problems):
            message = LINKS_MESSAGE
        else:
            message = CANNOT_RUN_MESSAGE
        return await _detail(guild_id, own, other, facts, message)
    except Exception as exc:
        logger.warning("Could not check a resumed rule's permissions (%s) guild=%s",
                       type(exc).__name__, guild_id)
        return None


async def close_rule_failures(guild_id: str, rule_id: str,
                              features: Iterable[str] = RULE_FAILURE_FEATURES) -> None:
    """Close one rule's open failures on the sides named (both by default): it was deleted, or
    no longer uses the channel that failed. Never fails the save it follows."""
    try:
        store = PermissionIncidents(db.permission_incidents())
        for key in features:
            await store.clear(str(guild_id), key, target=str(rule_id))
    except Exception as exc:
        logger.warning("Could not close a rule's permission failures (%s) guild=%s",
                       type(exc).__name__, guild_id)


async def _stored_rules(guild_id: str) -> list[dict] | None:
    doc = await db.guild_settings().find_one(
        {"guild_id": str(guild_id)}, {"rules.rule_id": 1, "rules.rule_name": 1},
    )
    return None if doc is None else list(doc.get("rules") or [])


async def present_rules(guild_id: str, feature_key: str) -> list[str] | None:
    """The rules this server still has, so the failure of a deleted one is not shown."""
    if feature_key not in RULE_FAILURE_FEATURES:
        return None
    rules = await _stored_rules(guild_id)
    return None if rules is None else [str(r.get("rule_id")) for r in rules]


async def rule_names(guild_id: str, targets: Iterable[str]) -> dict[str, str]:
    """The names of the rules a failure is about."""
    wanted = {str(t) for t in targets}
    return {
        str(r.get("rule_id")): str(r.get("rule_name") or "(unnamed)")
        for r in await _stored_rules(guild_id) or []
        if str(r.get("rule_id")) in wanted
    }
