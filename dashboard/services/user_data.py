"""User-scoped data for the privacy page: the two choices, the export, and the erasure.

Relay stores almost nothing about an individual member, and that is the honest headline
of this whole module. It is a message forwarder: it reads a message, reposts it, and
writes a delivery record that names the rule and the channels but NOT the author. So the
three places a member's own id can appear are:

  ``user_preferences``  their privacy choices, account-wide (``features``) and per
                        server (``guilds.<guild id>``) - written here and by
                        ``/privacy`` in Discord.
  ``audit_logs``        ``actor_id`` on an admin action they took, if they are an admin.
  ``guild_settings``    their id inside a rule's ``settings.author_filters`` lists, where
                        a server admin has singled them out to be always- or never-
                        relayed.
  ``entitlements``      ``user_id`` on a premium purchase they made.

``message_logs`` is deliberately absent and that is NOT an oversight: it carries
``original_message_id`` and channel ids but no author, so there is no way to look a
member up in it and nothing of theirs to return or delete. Do not "improve" that by
joining through Discord.

WHAT DELETE DOES, per owner ruling 2026-08-13 (full erasure):

  Removed  - their id is ``$pull``ed out of every rule's two author-filter USER lists
             (``allow_user_ids`` / ``deny_user_ids``), in every server in scope. This CHANGES WHAT GETS RELAYED: a deny entry that was
             keeping their messages out is gone, and an allow entry that was the only
             thing letting them through is gone too. The page says so before the member
             confirms. An "only copy these members" list they were the last entry of keeps
             ``NOBODY_ID`` in their place, so the rule copies nobody, not everybody.
  Kept     - audit entries, because a server keeps a complete record of who changed what.
  Kept     - their privacy choices, because an erasure must never switch relaying back on.
  Kept     - entitlements, because they are a purchase record.
  Impossible - copies already posted into a Discord channel. Relay does not own those
             messages and cannot delete them. Said plainly on the page rather than
             quietly left out of the count.

Every stored id in this database is a STRING. Querying with an int matches nothing,
silently.
"""

from __future__ import annotations

import time

from dashboard import db

#: The privacy toggles, in the order the page shows them. ``all`` is the master switch;
#: a ``True`` value means the member has OPTED OUT of that thing. Mirrors the bot-side
#: ``storage/settings/user_preferences.py`` - the two must move together.
PRIVACY_FEATURES: tuple[str, ...] = ("all", "relay_messages", "show_name")

#: A rule's author filters have four lists - allow/deny users and allow/deny roles - but
#: only the two USER lists can ever hold a member's own id; the role lists hold role ids.
#: Export and delete therefore look at exactly these two.
AUTHOR_USER_KEYS: tuple[str, ...] = ("allow_user_ids", "deny_user_ids")


def _strip(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "_id"}


def _default_features() -> dict[str, bool]:
    """Every toggle off - what a member with no stored document has."""
    return {name: False for name in PRIVACY_FEATURES}


def _normalize_features(stored: dict | None) -> dict[str, bool]:
    """Coerce a stored features map to exactly the known booleans."""
    stored = stored or {}
    return {name: bool(stored.get(name, False)) for name in PRIVACY_FEATURES}


def _named_in_rule(rule: dict, uid: str) -> list[str]:
    """Which author-filter lists of one rule name this member. Empty when none do."""
    filters = (rule.get("settings") or {}).get("author_filters") or {}
    hits: list[str] = []
    for key in AUTHOR_USER_KEYS:
        values = filters.get(key) or []
        if any(str(v) == uid for v in values):
            hits.append(key)
    return hits


def _id_forms(uid: str) -> list:
    """The str and int spellings of a member id, so a ``$pull`` removes either."""
    forms: list = [uid]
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
    ``rule_id`` with the positional ``$`` (as ``rule_service`` addresses a rule), so a
    rule added or removed meanwhile cannot move the write. A rule with no ``rule_id``
    falls back to its index, guarded by the same id check as before.
    """
    rule_id = rule.get("rule_id")
    pull_value = {"$in": _id_forms(uid)}
    if rule_id:
        flt: dict = {"guild_id": guild_id, "rules.rule_id": rule_id}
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


# ── Privacy preferences ──────────────────────────────────────────────────────


async def get_privacy(user_id: str) -> dict[str, bool]:
    """The member's privacy choices. No stored document means every toggle is off."""
    doc = await db.user_preferences().find_one({"user_id": str(user_id)})
    if not doc:
        return _default_features()
    return _normalize_features(doc.get("features"))


def _server_features(doc: dict | None) -> dict[str, dict[str, bool]]:
    """The member's per-server choices (``guilds.<guild id>``, set with ``/privacy``).

    A server is listed when its stored map holds at least one known toggle, on or off
    (``/privacy`` stores a switch turned back off as false). Each map is coerced like
    the account-wide one, so a toggle never saved for that server reads as off.
    """
    raw = (doc or {}).get("guilds")
    if not isinstance(raw, dict):
        return {}
    return {
        str(gid): _normalize_features(stored)
        for gid, stored in raw.items()
        if isinstance(stored, dict) and any(name in stored for name in PRIVACY_FEATURES)
    }


async def get_privacy_choices(user_id: str) -> dict:
    """Both kinds of choice: ``{"features": {...}, "guilds": {guild id: {...}}}``."""
    doc = await db.user_preferences().find_one({"user_id": str(user_id)})
    return {
        "features": _normalize_features((doc or {}).get("features")),
        "guilds": _server_features(doc),
    }


def _changes_update(user_id: str, features: dict, guilds: dict, now: int) -> dict:
    """The update for a save: one dotted ``$set`` per toggle that changed, nothing else.

    A brand-new document still gets every toggle of each map it touches, the others
    off, exactly as ``/privacy`` in Discord inserts one.
    """
    targets = [("features", features)] if features else []
    targets += [(f"guilds.{gid}", changes) for gid, changes in guilds.items()]
    to_set: dict = {}
    on_insert: dict = {"user_id": str(user_id), "created_at": now}
    for field, changes in targets:
        for name in PRIVACY_FEATURES:
            if name in changes:
                to_set[f"{field}.{name}"] = changes[name]
            else:
                on_insert[f"{field}.{name}"] = False
    to_set["updated_at"] = now
    return {"$set": to_set, "$setOnInsert": on_insert}


async def set_privacy(
    user_id: str,
    features: dict[str, bool],
    guilds: dict[str, dict[str, bool]] | None = None,
) -> dict:
    """Save only the choices given and return both kinds as stored afterwards.

    ``features`` holds account-wide toggles, ``guilds`` per-server ones keyed by guild
    id. Each toggle is written as its own dotted key, so a ``/privacy`` change to any
    other toggle that landed after the page was loaded is kept. The router validates;
    a toggle outside ``PRIVACY_FEATURES`` or a value that is not a bool raises
    ``ValueError`` here as a last guard.

    ``created_at`` is stamped on insert only, ``updated_at`` on every write, both as
    integer Unix seconds (the ecosystem convention). Forward-only: this never touches
    anything already stored, and never reaches into Discord.

    The bot empties its 60-second cache when its change stream delivers this write,
    and otherwise waits out the TTL, which is why the page promises the change takes
    effect "within about a minute" rather than instantly.
    """
    guilds = guilds or {}
    for changes in (features, *guilds.values()):
        for name, value in changes.items():
            if name not in PRIVACY_FEATURES or not isinstance(value, bool):
                raise ValueError(f"Unknown toggle or non-boolean value: {name!r}")
    if not features and not any(guilds.values()):
        raise ValueError("Nothing to save")
    now = int(time.time())
    await db.user_preferences().update_one(
        {"user_id": str(user_id)},
        _changes_update(user_id, features, guilds, now),
        upsert=True,
    )
    return await get_privacy_choices(user_id)


# ── Scope ────────────────────────────────────────────────────────────────────


async def distinct_guild_ids(user_id: str) -> set[str]:
    """Guild ids (as strings) where relay holds something of this member's.

    Drives the privacy page's scope picker, so it has to cover every guild-scoped thing
    the export and delete below reach: audit entries where they acted, and rules that
    name them. Their privacy choices and their entitlements are account-wide and
    contribute no guild of their own.
    """
    uid = str(user_id)
    ids: set[str] = set()

    async for doc in db.audit_logs().find({"actor_id": uid}, {"guild_id": 1}):
        if doc.get("guild_id") is not None:
            ids.add(str(doc["guild_id"]))

    # A rule names the member inside a nested array of arrays, which no index shape can
    # answer cheaply, so this reads the guilds that have rules at all and filters in
    # Python. Relay's guild count is small (tens), and the alternative is a $elemMatch
    # over four sibling arrays per rule.
    async for doc in db.guild_settings().find(
        {"rules": {"$exists": True, "$ne": []}}, {"guild_id": 1, "rules": 1}
    ):
        for rule in doc.get("rules") or []:
            if _named_in_rule(rule, uid):
                ids.add(str(doc.get("guild_id")))
                break

    return ids


# ── Export ───────────────────────────────────────────────────────────────────


async def export_all(user_id: str, guild_id: str | None = None) -> dict:
    """Everything relay holds for one member, optionally scoped to one server.

    Small by design - see the module docstring for why, and for what deliberately is not
    in here. The payload carries a ``notes`` block saying that in the file itself, so a
    member reading the download outside the dashboard is not left wondering whether the
    export is thin or broken.
    """
    uid = str(user_id)
    gid = str(guild_id) if guild_id is not None else None

    audit_match: dict = {"actor_id": uid}
    if gid is not None:
        audit_match["guild_id"] = gid
    audit_entries = [_strip(doc) async for doc in db.audit_logs().find(audit_match)]

    settings_match: dict = {"rules": {"$exists": True, "$ne": []}}
    if gid is not None:
        settings_match["guild_id"] = gid
    rule_mentions: list[dict] = []
    async for doc in db.guild_settings().find(
        settings_match, {"guild_id": 1, "rules": 1}
    ):
        for rule in doc.get("rules") or []:
            hits = _named_in_rule(rule, uid)
            if not hits:
                continue
            rule_mentions.append({
                "guild_id": str(doc.get("guild_id") or ""),
                "rule_id": str(rule.get("rule_id") or ""),
                "rule_name": rule.get("rule_name") or "",
                "is_active": bool(rule.get("is_active")),
                "source_channel_id": str(rule.get("source_channel_id") or ""),
                "destination_channel_id": str(rule.get("destination_channel_id") or ""),
                "listed_in": hits,
            })

    # Entitlements are account-wide (a purchase, not a server's data), so they are always
    # included even on a scoped export.
    entitlements = [_strip(doc) async for doc in db.entitlements().find({"user_id": uid})]

    privacy_doc = await db.user_preferences().find_one({"user_id": uid})
    # Per-server choices set with /privacy: every server's on a full export, only the
    # requested server's on a scoped one (another server's choice is that server's).
    server_features = _server_features(privacy_doc)
    if gid is not None:
        server_features = {k: v for k, v in server_features.items() if k == gid}
    privacy_preferences = {
        "features": _normalize_features((privacy_doc or {}).get("features")),
        "guilds": server_features,
        "created_at": (privacy_doc or {}).get("created_at"),
        "updated_at": (privacy_doc or {}).get("updated_at"),
        "stored": privacy_doc is not None,
    }

    return {
        "user_id": uid,
        "guild_id": gid,
        "privacy_preferences": privacy_preferences,
        "audit_log_entries": audit_entries,
        "rules_naming_you": rule_mentions,
        "premium_entitlements": entitlements,
        "notes": [
            "This file is small because Stygian Relay stores almost nothing about you.",
            "It forwards messages; it does not keep the messages it forwards.",
            "The delivery record it writes for each forwarded message names the rule and "
            "the channels, not the author, so there is nothing of yours in it to export.",
            "Copies already posted into a Discord channel belong to that channel and are "
            "not included here.",
        ],
    }


# ── Delete ───────────────────────────────────────────────────────────────────


async def delete_all(user_id: str, guild_id: str | None = None) -> dict[str, int]:
    """Full erasure of the member's id from relay's rules, optionally in one server.

    Owner ruling 2026-08-13: this is a FULL erasure, so their id comes out of every
    rule's author-filter lists rather than being left in place. That changes what the
    server relays - the page states it before the member confirms.

    Returns per-item counts. ``rules_unnamed`` counts rules whose filters were edited,
    not rules deleted; no rule is ever deleted by a member's erasure request.
    """
    uid = str(user_id)
    gid = str(guild_id) if guild_id is not None else None

    settings_match: dict = {"rules": {"$exists": True, "$ne": []}}
    if gid is not None:
        settings_match["guild_id"] = gid

    rules_unnamed = 0
    async for doc in db.guild_settings().find(
        settings_match, {"guild_id": 1, "rules": 1}
    ):
        rules = doc.get("rules") or []
        for index, rule in enumerate(rules):
            hits = _named_in_rule(rule, uid)
            if not hits:
                continue
            # Only this member's id is pulled, from only the lists that hold it, in the
            # rule found by its rule_id: never a rewrite of the whole author_filters map,
            # which would undo an admin's edit made between this read and the write.
            if await _unname_rule(
                db.guild_settings(), str(doc.get("guild_id")), index, rule, hits, uid
            ):
                rules_unnamed += 1

    return {"rules_unnamed": rules_unnamed}
