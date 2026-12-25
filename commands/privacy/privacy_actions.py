"""
Privacy Actions for Stygian-Relay - opt-out toggles and rule-filter erasure.

Mirrors dashboard/services/user_data.py over the bot's db_manager so toggles
invalidate storage.settings.user_preferences immediately and erasure removes
the user from forwarding rule author_filters consistently with the dashboard.
"""

from __future__ import annotations

import time
from typing import Any

from discord.ext import commands

from storage.log import get_logger
from storage.settings.collections import USER_PREFERENCES
from storage.settings.user_preferences import (
    FLAGS_FIELD,
    PREFERENCE_FLAGS,
    preference_cache,
)

logger = get_logger("PrivacyActions")

AUTHOR_USER_KEYS: tuple[str, ...] = ("allow_user_ids", "deny_user_ids")


def _default_features() -> dict[str, bool]:
    return {name: False for name in PREFERENCE_FLAGS}


def _normalize_features(stored: dict | None) -> dict[str, bool]:
    stored = stored or {}
    return {name: bool(stored.get(name, False)) for name in PREFERENCE_FLAGS}


def _named_in_rule(rule: dict, uid: str) -> list[str]:
    filters = (rule.get("settings") or {}).get("author_filters") or {}
    hits: list[str] = []
    for key in AUTHOR_USER_KEYS:
        values = filters.get(key) or []
        if any(str(v) == uid for v in values):
            hits.append(key)
    return hits


def _id_forms(uid: str) -> list[Any]:
    """The str and int spellings of a member id, so a ``$pull`` removes either."""
    forms: list[Any] = [uid]
    try:
        forms.append(int(uid))
    except (TypeError, ValueError):
        pass
    return forms


def _unname_write(
    guild_id: str, index: int, rule: dict, hits: list[str], uid: str
) -> tuple[dict, dict]:
    """The filter and update that take this member's id out of one rule's lists.

    A ``$pull`` of just that id from just the lists that hold it, so nothing else in
    the rule is rewritten: an admin's concurrent edit to another filter key survives.
    ``_unname_rule`` keeps an "only copy" list from ending up empty. The rule is found by its
    ``rule_id`` with the positional ``$`` (how the rest of relay addresses a rule), so a
    rule added or removed meanwhile cannot move the write. A rule with no ``rule_id``
    falls back to its index, guarded by the same id check as before.
    """
    rule_id = rule.get("rule_id")
    pull_value = {"$in": _id_forms(uid)}
    if rule_id:
        flt: dict[str, Any] = {"guild_id": guild_id, "rules.rule_id": rule_id}
        prefix = "rules.$"
    else:
        flt = {"guild_id": guild_id, f"rules.{index}.rule_id": rule_id}
        prefix = f"rules.{index}"
    pull = {f"{prefix}.settings.author_filters.{key}": pull_value for key in hits}
    return flt, {"$pull": pull}


#: Left in an "only copy these members" list when a deletion would empty it. An empty list
#: means "copy everyone", so the rule would start copying the whole server; "0" is nobody's
#: id, so it copies nobody until an admin changes the list (owner ruling 2026-12-25).
NOBODY_ID = "0"


def _others_allowed(rule_id: str, uid: str) -> dict:
    """Matches while the rule still allows somebody other than this member. MongoDB checks
    it inside the write, so two members deleting at once cannot empty the list."""
    lists = "$$r.settings.author_filters"
    not_member = [{"$ne": ["$$u", form]} for form in _id_forms(uid)]
    return {"$expr": {"$gt": [{"$size": {"$filter": {
        "input": {"$ifNull": ["$rules", []]},
        "as": "r",
        "cond": {"$and": [
            {"$eq": ["$$r.rule_id", rule_id]},
            {"$or": [
                {"$gt": [{"$size": {"$filter": {
                    "input": {"$ifNull": [f"{lists}.allow_user_ids", []]},
                    "as": "u",
                    "cond": {"$and": not_member},
                }}}, 0]},
                {"$gt": [{"$size": {"$ifNull": [f"{lists}.allow_role_ids", []]}}, 0]},
            ]},
        ]},
    }}}, 0]}}


async def _unname_rule(
    coll, guild_id: str, index: int, rule: dict, hits: list[str], uid: str
) -> bool:
    """Take this member's id out of one rule. True when the rule changed."""
    flt, update = _unname_write(guild_id, index, rule, hits, uid)
    if "allow_user_ids" in hits:
        rule_id = rule.get("rule_id")
        if rule_id:
            result = await coll.update_one({**flt, **_others_allowed(rule_id, uid)}, update)
            if result.matched_count > 0:
                return result.modified_count > 0
        # They were the last one allowed. The stand-in goes in before the id comes out, so
        # the list is never empty in between.
        field = next(f for f in update["$pull"] if f.endswith(".allow_user_ids"))
        await coll.update_one(flt, {"$push": {field: NOBODY_ID}})
    result = await coll.update_one(flt, update)
    return result.modified_count > 0


async def get_privacy_flags(
    bot: commands.Bot, user_id: int, guild_id: int | None = None
) -> dict[str, bool]:
    """Load the member's relay privacy toggles (account-wide or per-server)."""
    db_manager = getattr(bot, "db_manager", None)
    if not db_manager:
        return _default_features()
    mgr = db_manager.get_collection_manager(USER_PREFERENCES)
    doc = await mgr.find_one({"user_id": str(user_id)})
    if not doc:
        return _default_features()
    if guild_id is None:
        return _normalize_features(doc.get(FLAGS_FIELD))
    return _normalize_features((doc.get("guilds") or {}).get(str(guild_id)))


async def set_privacy_flag(
    bot: commands.Bot, user_id: int, guild_id: int | None, key: str, value: bool
) -> dict[str, bool]:
    """Persist one relay privacy toggle (account-wide or per-server) and invalidate cache."""
    current = await get_privacy_flags(bot, user_id, guild_id)
    if key not in current:
        return current
    current[key] = bool(value)

    uid = str(user_id)
    db_manager = getattr(bot, "db_manager", None)
    if db_manager:
        mgr = db_manager.get_collection_manager(USER_PREFERENCES)
        now = int(time.time())
        target_field = FLAGS_FIELD if guild_id is None else f"guilds.{guild_id}"
        # Write only the switch that changed: writing the whole map would undo a
        # dashboard save to another switch that landed after the read above. A new
        # document still gets the full map, with the other switches off.
        siblings = {f"{target_field}.{name}": False for name in current if name != key}
        await mgr.collection.update_one(
            {"user_id": uid},
            {
                "$set": {f"{target_field}.{key}": current[key], "updated_at": now},
                "$setOnInsert": {"user_id": uid, "created_at": now, **siblings},
            },
            upsert=True,
        )

    try:
        preference_cache().invalidate(uid)
    except Exception:
        pass
    return current


async def delete_user_data(
    bot: commands.Bot, user_id: int, guild_id: int | None
) -> dict[str, int]:
    """Remove the member's ID from every forwarding rule's author_filters in scope."""
    db_manager = getattr(bot, "db_manager", None)
    if not db_manager:
        logger.error("db_manager not available for user data deletion")
        return {"rules_unnamed": 0}

    uid = str(user_id)
    gid = str(guild_id) if guild_id is not None else None

    settings_match: dict[str, Any] = {"rules": {"$exists": True, "$ne": []}}
    if gid is not None:
        settings_match["guild_id"] = gid

    col = db_manager.get_collection_manager("guild_settings").collection
    rules_unnamed = 0
    async for doc in col.find(settings_match, {"guild_id": 1, "rules": 1}):
        rules = doc.get("rules") or []
        for index, rule in enumerate(rules):
            hits = _named_in_rule(rule, uid)
            if not hits:
                continue
            if await _unname_rule(col, str(doc.get("guild_id")), index, rule, hits, uid):
                rules_unnamed += 1

    logger.info(
        f"User data deletion complete for user {uid} (guild={guild_id}): rules_unnamed={rules_unnamed}"
    )
    return {"rules_unnamed": rules_unnamed}
