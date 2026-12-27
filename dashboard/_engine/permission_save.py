# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""The settings save's permission plumbing (round D2a, 2026-12-22, opt-in).

TheCodex and TheHost each wrote these by hand in their ``routers/settings.py``; the owner
ruling "drift is not acceptable" (2026-12-21) moved them here. What stays in a bot is what
is genuinely its own: which sections it saves, its id field tables, the words naming each
picker, its premium gates and its requirement rules.

What a bot's settings PUT gets from here:

- **The values the manifest reads.** ``permission_sections(manifest)`` (every config
  section a setting or switch path sits in), ``resolve_sections`` (each section as the bot
  resolves it: its defaults, what is stored, then what the save sends) and
  ``permission_values`` (dotted path -> value, as the panel's ``PERMISSION_VALUES`` gives
  them: a switch as a bool, its declared default when unset; a path with a resolver read
  through it, such as TheHost's counting channels under the premium gate; anything else as
  resolved). These are the ``before`` / ``after`` of ``enforce_settings(switched=)``.
- **What a save judges.** ``id_changed``, ``added_ids``, ``changed_buckets`` and
  ``changed_ids`` (the ids a save sets that differ from what is stored), and
  ``setting_checks`` (every changed picker setting with the value to judge, ready for
  ``enforce_settings(settings=)``: a single id when it changed, only the ids a list ADDS,
  only the buckets a mapping changes; a value left as stored is never judged again).
- **The fail-closed foreign id checks.** ``refuse_foreign_channels`` and
  ``refuse_foreign_roles``: a changed channel or an added role that is not in THIS server
  is refused in plain text, and a channel or role list that cannot be read refuses too
  (a security boundary, not a convenience check; the permission core skips a missing id
  by design, so these stay in front of it). The status is the bot's (TheCodex 400,
  TheHost 422).
- **The Manage Server re-ask.** ``require_manage_for_access_change``: a save that changes
  the set of Panel Access Roles needs Manage Server itself, asked of Discord now (403,
  ``ACCESS_ROLES_NEED_MANAGE``), as the panel node's ``manage_guild_pre_check``.

A dashboard that imports nothing from here behaves exactly as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from fastapi import HTTPException

from dashboard._engine.auth.panel_access import has_manage_guild
from dashboard._engine.discord_cache import discord_cache
from dashboard._engine.permissions import SettingCheck, switch_paths
from storage.permissions import Manifest, read_path

#: A changed channel that is not in the server could not be checked: its channel list did
#: not come back. Fails CLOSED.
CHANNEL_LIST_UNREADABLE = (
    "Could not check that channel against this server's channel list. Try again in a moment."
)
#: The same for a role.
ROLE_LIST_UNREADABLE = (
    "Could not check that role against this server's role list. Try again in a moment."
)
#: A changed channel that is not in this server, when the bot names no picker.
CHANNEL_NOT_HERE = "That channel is not in this server. Pick one of this server's channels."
#: A changed or added role that is not in this server, when the bot names no picker.
ROLE_NOT_HERE = "That role is not in this server. Pick one of this server's roles."
#: A save changing who can manage the bot, by a member without Manage Server (403).
ACCESS_ROLES_NEED_MANAGE = (
    "Only members with the Manage Server permission can change who can manage this bot."
)

_MISSING = object()


# -- The values the manifest reads --------------------------------------------------------


def permission_sections(manifest: Manifest) -> Tuple[str, ...]:
    """Every config section a manifest setting, switch path or (round E1, 2026-12-22) lock
    path sits in (the part before the first dot), in manifest order, each once: what a
    dashboard resolves before a save and snapshots as stored."""
    return tuple(dict.fromkeys(path.partition(".")[0] for path in _manifest_paths(manifest)))


def _manifest_paths(manifest: Manifest) -> Tuple[str, ...]:
    """Every dotted path the manifest reads: settings, switches and lock paths, each once."""
    return tuple(dict.fromkeys(
        (*manifest.settings(), *switch_paths(manifest), *manifest.lock_settings())))


def resolve_sections(manifest: Manifest, stored: Any, sent: Any = None, *,
                     defaults: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Each section of ``permission_sections(manifest)`` as the bot resolves it: its
    ``defaults`` entry (when given), then the stored section, then (for the state once the
    save lands) the sent section, each laid over the last.

    ``stored`` and ``sent`` map a section name to its dict (a guild config document, or a
    save's payload). A section that is missing or not a dict adds nothing. Returns a new
    dict per section; nothing given is changed.

    A setting stored at the TOP level of the document (2026-12-27: a manifest path without
    a dot, such as EcomRebuild's ``level_roles``) is one value and is saved whole, so it is
    never merged: the newest layer that holds it is its value (an entry the save dropped is
    gone), None when no layer does."""
    stored = stored if isinstance(stored, Mapping) else {}
    sent = sent if isinstance(sent, Mapping) else {}
    defaults = defaults if isinstance(defaults, Mapping) else {}
    out: Dict[str, Any] = {}
    whole = {path for path in _manifest_paths(manifest) if "." not in path}
    for name in permission_sections(manifest):
        if name in whole:
            out[name] = next((layer[name] for layer in (sent, stored, defaults) if name in layer), None)
            continue
        merged: dict = {}
        for layer in (defaults.get(name), stored.get(name), sent.get(name)):
            if isinstance(layer, Mapping):
                merged.update(layer)
        out[name] = merged
    return out


def _lookup(section: Mapping[str, Any], key: str, default: Any) -> Any:
    """The value at dotted ``key`` inside ``section``, ``default`` when a step is missing
    (a key present with None reads as None, as ``dict.get`` does)."""
    current: Any = section
    for part in key.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return default
        current = current[part]
    return current


def permission_values(manifest: Manifest, sections: Any, *,
                      switch_defaults: Optional[Mapping[str, Any]] = None,
                      resolvers: Optional[Mapping[str, Callable[[Any], Any]]] = None,
                      ) -> Dict[str, Any]:
    """The manifest's settings and switch paths (dotted path -> value) from resolved
    sections, as the bot's ``PERMISSION_VALUES`` gives them to the panel:

    - a switch path (``switch_paths``): a bool, read as its panel toggle reads it, the
      ``switch_defaults`` entry (else False) when the key is missing;
    - a path in ``resolvers``: the resolver's answer for the stored value (TheHost: only
      the counting channels active under the premium gate);
    - anything else: the value as resolved, None when unset.

    Round E1 (2026-12-22): the paths a manifest ``SettingsLock`` reads
    (``Manifest.lock_settings``) are included too, so ``enforce_settings(switched=)`` can
    judge a locked change; nothing more for a manifest without ``locks``.

    A section that is missing or not a dict reads every one of its paths as None. A path
    without a dot (2026-12-27) is a setting at the top level: its value is the section
    itself, a switch there reading its default when it is missing."""
    switches = set(switch_paths(manifest))
    switch_defaults = switch_defaults or {}
    resolvers = resolvers or {}
    sections = sections if isinstance(sections, Mapping) else {}
    values: Dict[str, Any] = {}
    for path in _manifest_paths(manifest):
        name, _, key = path.partition(".")
        section = sections.get(name)
        if not key:
            if path in switches:
                section = bool(switch_defaults.get(path, False) if section is None else section)
            elif path in resolvers:
                section = resolvers[path](section)
            values[path] = section
        elif not isinstance(section, Mapping):
            values[path] = None
        elif path in switches:
            values[path] = bool(_lookup(section, key, switch_defaults.get(path, False)))
        elif path in resolvers:
            values[path] = resolvers[path](_lookup(section, key, None))
        else:
            values[path] = read_path(section, key)
    return values


# -- What a save judges ---------------------------------------------------------------------


def id_changed(new: Any, old: Any) -> bool:
    """True when ``new`` sets an id other than ``old`` (compared as text, so an int and its
    string are the same id). Clearing (None or "") is never a change to judge."""
    return new not in (None, "") and str(new) != str(old or "")


def added_ids(new: Any, old: Any) -> List[str]:
    """The ids in list ``new`` that list ``old`` does not hold, as text, in order, each
    once. ``new`` that is not a list adds nothing."""
    if not isinstance(new, (list, tuple)):
        return []
    kept = {str(v) for v in old} if isinstance(old, (list, tuple)) else set()
    return list(dict.fromkeys(str(v) for v in new if v not in (None, "") and str(v) not in kept))


def changed_buckets(new: Any, old: Any) -> Dict[Any, Any]:
    """The entries of mapping ``new`` (bucket -> id) whose id changed from ``old``'s entry
    for the same bucket (``id_changed``), in order. ``new`` that is not a mapping changes
    nothing."""
    if not isinstance(new, Mapping):
        return {}
    old = old if isinstance(old, Mapping) else {}
    return {bucket: cid for bucket, cid in new.items() if id_changed(cid, old.get(bucket))}


def changed_ids(value: Mapping[str, Any], existing: Any, *, scalars: Iterable[str] = (),
                lists: Iterable[str] = (), buckets: Iterable[str] = ()) -> List[str]:
    """Every id one section's save sets that is not already stored, as text: each scalar
    field sent with a changed id, then the ids each list field ADDS, then the changed ids
    of each mapping field. For a fail-closed "is it in this server" check of everything a
    save points the bot at."""
    existing = existing if isinstance(existing, Mapping) else {}
    out: List[str] = []
    for key in scalars:
        if key in value and id_changed(value[key], existing.get(key)):
            out.append(str(value[key]))
    for key in lists:
        if isinstance(value.get(key), list):
            stored = {str(r) for r in (existing.get(key) or [])}
            out.extend(str(r) for r in value[key] if r not in (None, "") and str(r) not in stored)
    for key in buckets:
        out.extend(str(cid) for cid in changed_buckets(value.get(key), existing.get(key) or {}).values())
    return out


def judged_settings(manifest: Manifest, settings: Iterable[str], sent: Any, stored: Any, *,
                    order: Optional[Sequence[str]] = None) -> List[Tuple[str, Any]]:
    """Every setting in ``settings`` (dotted paths) this save changes, with the value to
    judge it by, sorted by ``order`` (default ``manifest.settings()``):

    - a list sent: only the ids it ADDS (``added_ids``), when there are any (Panel Access
      Roles, counting channels, house roles);
    - a mapping sent: only the buckets whose id changed (``changed_buckets``), when there
      are any (TheCodex's drops tracker channels);
    - a mapping sent whose KEYS are the ids (``ids="keys"``, 2026-12-27: EcomRebuild's level
      roles and channel multipliers): only the keys it ADDS, so another level or multiplier
      on a stored id is not judged again;
    - anything else: the id sent, when it changed (``id_changed``).

    ``sent`` and ``stored`` map a section name to its dict (the save's payload and the
    stored document); a setting whose section or key the save does not send is not
    judged."""
    sent = sent if isinstance(sent, Mapping) else {}
    stored = stored if isinstance(stored, Mapping) else {}
    judged: Dict[str, Any] = {}
    for path in settings:
        name, _, key = path.partition(".")
        if key:
            value, existing = sent.get(name), stored.get(name)
        else:  # stored at the top level (2026-12-27)
            key, value, existing = name, sent, stored
        if not isinstance(value, Mapping) or key not in value:
            continue
        existing = existing if isinstance(existing, Mapping) else {}
        new = value[key]
        if isinstance(new, (list, tuple)):
            added = added_ids(new, existing.get(key))
            if added:
                judged[path] = added
        elif isinstance(new, Mapping):
            if manifest.ids_mode(path) == "keys":
                kept = {str(k) for k in (existing.get(key) or {})}
                changed = {k: v for k, v in new.items() if str(k) not in kept}
            else:
                changed = changed_buckets(new, existing.get(key))
            if changed:
                judged[path] = changed
        elif id_changed(new, existing.get(key)):
            judged[path] = new
    ranks = list(order) if order is not None else list(manifest.settings())

    def rank(path: str) -> int:
        return ranks.index(path) if path in ranks else len(ranks)

    return sorted(judged.items(), key=lambda item: rank(item[0]))


def setting_checks(manifest: Manifest, setting_features: Mapping[str, str], sent: Any,
                   stored: Any, after: Mapping[str, Any], *,
                   order: Optional[Sequence[str]] = None) -> List[SettingCheck]:
    """The ``settings=`` of ``enforce_settings`` for one save: for each setting of
    ``setting_features`` (dotted setting -> the manifest feature its panel picker names)
    this save changes (``judged_settings``), ``(setting, after with the setting replaced by
    the value to judge, feature)``. ``after`` is ``permission_values`` once the save
    lands."""
    checks: List[SettingCheck] = []
    for setting, judged in judged_settings(manifest, setting_features, sent, stored, order=order):
        values = dict(after)
        values[setting] = judged
        checks.append((setting, values, setting_features[setting]))
    return checks


# -- The fail-closed foreign id checks ------------------------------------------------------


@dataclass(frozen=True)
class ChannelPick:
    """One channel a save points the bot at, for ``refuse_foreign_channels``: its id, what
    to say when it is not in the server, and (optional) the Discord channel types its
    picker offers with what to say when it is another type."""

    id: Any
    not_here: str = CHANNEL_NOT_HERE
    types: Optional[Tuple[int, ...]] = None
    wrong_type: str = ""


async def refuse_foreign_channels(guild_id: Any, picks: Iterable[ChannelPick], *,
                                  status_code: int, each_once: bool = False) -> Dict[str, dict]:
    """Refuse, in plain text, a picked channel that is not in this server or is not a
    type its picker offers; an unreadable (or empty) channel list refuses
    (``CHANNEL_LIST_UNREADABLE``, fails CLOSED: a channel of another server is a security
    boundary). Every failing pick's text, in order, joined by a space (``each_once``: each
    text once), with ``status_code``.

    Returns the server's channel list by id (``{}`` when there was nothing to check), for
    a bot's own placement rules on the same read."""
    picks = list(picks)
    if not picks:
        return {}
    channels = await discord_cache.guild_channels_raw(str(guild_id))
    if not channels:
        raise HTTPException(status_code=status_code, detail=CHANNEL_LIST_UNREADABLE)
    by_id = {str(c["id"]): c for c in channels}
    texts: List[str] = []
    for pick in picks:
        channel = by_id.get(str(pick.id))
        if channel is None:
            texts.append(pick.not_here)
        elif pick.types is not None and channel.get("type") not in pick.types:
            texts.append(pick.wrong_type)
    if texts:
        if each_once:
            texts = list(dict.fromkeys(texts))
        raise HTTPException(status_code=status_code, detail=" ".join(texts))
    return by_id


async def refuse_foreign_roles(guild_id: Any, picks: Iterable[Tuple[Iterable[Any], str]], *,
                               status_code: int) -> None:
    """Refuse, in plain text, a save whose role picks include a role that is not in this
    server: each pick is ``(ids, text)`` (a picker's changed or added role ids, and what to
    say), the first failing pick's text answers. The role list is read once, only when a
    pick holds an id; an unreadable (or empty) list refuses (``ROLE_LIST_UNREADABLE``, fails
    CLOSED: a role id grants something). A role already stored is not passed in, so it is
    never judged again."""
    checks = [(list(ids), text) for ids, text in picks]
    checks = [(ids, text) for ids, text in checks if ids]
    if not checks:
        return
    roles = await discord_cache.guild_roles_raw(str(guild_id))
    if not roles:
        raise HTTPException(status_code=status_code, detail=ROLE_LIST_UNREADABLE)
    present = {str(r["id"]) for r in roles}
    for ids, text in checks:
        if any(str(rid) not in present for rid in ids):
            raise HTTPException(status_code=status_code, detail=text)


# -- The Manage Server re-ask ----------------------------------------------------------------


def _access_role_set(ids: Any, lists_only: bool) -> set:
    if lists_only:
        return {str(r) for r in ids if r not in (None, "")} if isinstance(ids, list) else set()
    return {str(r) for r in (ids or []) if r is not None}


def access_roles_changed(value: Mapping[str, Any], existing: Any, *,
                         key: str = "admin_role_ids", lists_only: bool = False) -> bool:
    """True when this section's save sends ``key`` and its role ids differ from what is
    stored, compared as a set of ids as text (a re-save in another order or id type is no
    change).

    ``lists_only`` is how a bot reads the two lists: False (TheCodex) takes every id that
    is not None from whatever is there; True (TheHost) takes only a list, and a blank id
    ("") in it is no id."""
    if key not in value:
        return False
    existing = existing if isinstance(existing, Mapping) else {}
    wanted = _access_role_set(value.get(key), lists_only)
    stored = _access_role_set(existing.get(key), lists_only)
    return wanted != stored


async def require_manage_for_access_change(
    session: dict, guild_id: Any, value: Mapping[str, Any], existing: Any, *,
    key: str = "admin_role_ids",
    lists_only: bool = False,
    has_manage: Optional[Callable[..., Any]] = None,
) -> None:
    """403 (``ACCESS_ROLES_NEED_MANAGE``) when this save changes the Panel Access Roles
    (``access_roles_changed``, with ``lists_only``) and the member lacks Manage Server, asked of Discord now
    (``fresh=True``), as the panel node's ``manage_guild_pre_check``: otherwise a Panel
    Access Role holder could hand that access to anyone. An unchanged re-save passes
    without asking. ``has_manage`` is the check to ask (default the engine's
    ``has_manage_guild``), so a bot can hand in the one its own module holds."""
    if not access_roles_changed(value, existing, key=key, lists_only=lists_only):
        return
    check = has_manage if has_manage is not None else has_manage_guild
    if not await check(session, str(guild_id), fresh=True):
        raise HTTPException(status_code=403, detail=ACCESS_ROLES_NEED_MANAGE)


__all__ = [
    "ACCESS_ROLES_NEED_MANAGE",
    "CHANNEL_LIST_UNREADABLE",
    "CHANNEL_NOT_HERE",
    "ChannelPick",
    "ROLE_LIST_UNREADABLE",
    "ROLE_NOT_HERE",
    "access_roles_changed",
    "added_ids",
    "changed_buckets",
    "changed_ids",
    "id_changed",
    "judged_settings",
    "permission_sections",
    "permission_values",
    "refuse_foreign_channels",
    "refuse_foreign_roles",
    "require_manage_for_access_change",
    "resolve_sections",
    "setting_checks",
]
