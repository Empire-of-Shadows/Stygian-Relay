# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""The dashboard half of the fleet permission system (added 2026-12-20, opt-in).

The bot's permission manifest (``storage/settings/permissions.py``) is read through the
storage engine's evaluator (``storage.permissions``) against facts this module fills from
the dashboard's Discord cache. Design: the vault note ``02 - EmpireSystems/Permission
System Design.md`` (sections 3, 5 and 6).

What it gives a bot's dashboard:

- ``dashboard_facts(guild_id)``: a ``StaticFacts`` from ``discord_cache``: the bot's
  server-wide permission bits, its bits in every channel (the same overwrite resolver the
  cache already uses, ``compute_channel_permissions``), every role, the bot's top role and
  its own managed role's bits. Anything Discord would not give is left unknown (None, or
  ``roles_known`` / ``channels_known`` False), so the evaluator's rules apply: bot-ability
  checks fail OPEN, a role the bot assigns or that grants access fails CLOSED. Never raises
  for a Discord failure.
- ``check_feature(manifest, key, values, guild_id, old_values=None)``: ``evaluate`` (or
  ``evaluate_switch_on`` when ``old_values`` is given) over those facts.
- ``permission_problem_detail(verdict, ...)``: the 422 body every settings page can show
  with the engine frontend's ``PermissionProblem`` component::

      {"message": str,
       "problems": [{"text", "missing", "fixable_by_grant", "setting"}],
       "warnings": [same shape],
       "grant_url": str | None}

  ``raise_for_verdict`` raises it as ``HTTPException(422)``; ``enforce_feature`` checks and
  raises in one call and hands back the verdict (for its warnings) when nothing is refused.
- ``enforce_setting(manifest, setting, values, guild_id, feature_key=)``: the same for ONE
  changed picker setting, through the core's ``evaluate_setting`` (the feature it belongs
  to checked as if on, so an unusable channel or role is refused whatever the switch says;
  another feature reading the setting only while it is on).

- ``enforce_settings(manifest, guild_id, settings=[...], switches=[...], own_problems=)``
  (2026-12-20): every check of one save over one facts read, refused in ONE 422 listing
  every problem, each text once, with one grant link (``check_settings`` is the same
  without raising).

Which one a settings PUT uses:

- a changed channel or role setting: ``enforce_setting`` (once per changed setting);
- a switch going ON: ``enforce_feature`` with ``old_values`` (the switch-on check of the
  whole feature against what is stored);
- both at once, so a save refused for several things says all of them:
  ``enforce_settings`` with the same arguments as ``settings`` and ``switches`` entries;
- never ``enforce_feature`` without ``old_values`` for a plain save, which would refuse an
  unrelated change for an old problem elsewhere in the feature.
- ``make_permission_router(guild_admin=, incidents_collection=, manifest_getter=)``:
  ``GET /guilds/{guild_id}/permission-incidents``, the server's open runtime permission
  failures (``PermissionIncidents``) for the overview and the settings pages.

Nothing here leaks internals: no exception text, no token, no call-site note. The grant
link is Discord's public authorize page for this bot and server.

Usage (in a bot's ``routers/settings.py``)::

    from dashboard._engine import permissions as perm
    from storage.settings.permissions import MANIFEST

    stored = perm.stored_values(MANIFEST, stored_doc)
    # A changed picker setting (the "changed values" checks), the whole submission laid
    # over what is stored:
    after = perm.stored_values(MANIFEST, stored_doc, overrides=submitted_dotted)
    verdict = await perm.enforce_setting(MANIFEST, "counting.channel_ids", after, guild_id,
                                         feature_key="counting")
    # Or only when this save switches the feature on (the SWITCH_NEEDS rule):
    verdict = await perm.enforce_feature(MANIFEST, "counting", submitted_dotted, guild_id,
                                         old_values=stored)
    # Nothing refused; the warnings go back with the saved answer:
    warnings = await perm.detail_for(verdict, guild_id) if verdict.warnings else None

A dashboard that imports nothing from here behaves exactly as before.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException

from dashboard._engine.discord_cache import compute_channel_permissions, discord_cache
from storage.permissions import (
    Manifest,
    PermissionIncidents,
    Problem,
    RoleFacts,
    StaticFacts,
    Verdict,
    evaluate,
    evaluate_setting,
    evaluate_switch_on,
    grant_url,
    has,
    is_known,
    read_path,
)

logger = logging.getLogger("dashboard.permissions")

#: The 422 ``message`` when nothing more specific is given.
PROBLEM_MESSAGE = "The bot cannot do this yet."
#: The ``message`` of a detail that carries only warnings.
WARNING_MESSAGE = "The bot can do this, but not all of it yet."
#: The sentence above the Grant permissions button (the admin panel's
#: ``permission_checks.GRANT_LINK_SENTENCE``; the frontend component carries the same words).
GRANT_LINK_SENTENCE = (
    "Someone with Manage Server can grant the missing server permissions with the button below."
)


# -- Facts from the dashboard cache ---------------------------------------------------


def _role_key(role: Mapping[str, Any]) -> Tuple[int, int]:
    """discord.py's role order: a higher position is higher, and at one position the role
    with the LOWER id is higher (``Role.__lt__``). Larger key = higher role."""
    try:
        rid = int(role.get("id"))
    except (TypeError, ValueError):
        rid = 0
    return int(role.get("position") or 0), -rid


def _role_facts(role: Mapping[str, Any], guild_id: str) -> RoleFacts:
    return RoleFacts(
        id=str(role.get("id")),
        name=str(role.get("name") or ""),
        position=int(role.get("position") or 0),
        managed=bool(role.get("managed", False)),
        is_default=str(role.get("id")) == guild_id,
        mentionable=bool(role.get("mentionable", False)),
        permissions=int(role.get("permissions") or 0),
    )


async def _quiet(what: str, guild_id: str, call: Callable[[], Any], default: Any) -> Any:
    """Await one cache read; any failure is logged (type only) and read as ``default``."""
    try:
        return await call()
    except Exception as exc:  # a Discord or transport failure must never reach a route
        logger.warning("Permission facts: %s for guild %s could not be read (%s)",
                       what, guild_id, type(exc).__name__)
        return default


async def dashboard_facts(guild_id: Any, *, need_roles: bool = True,
                          need_channels: bool = True) -> StaticFacts:
    """What Discord says about one server, as the evaluator reads it.

    - ``server``: the bot's server-wide bits (@everyone plus its roles; every bit under
      Administrator), None when the bot id, the role list or the bot's member record could
      not be read.
    - ``channels``: every channel id -> the bot's bits there after the channel's
      overwrites (None when the bot's own data could not be read). An empty or unreadable
      channel list sets ``channels_known`` False, so a channel check fails open.
    - ``roles``: every role as ``RoleFacts``. An unreadable role list sets ``roles_known``
      False, so an assigned or access-granting role fails closed.
    - ``top_role``: the bot's highest role (discord.py's order; @everyone when it holds no
      other), None when not known.
    - ``self_role``: the bits of the bot's own integration role (what a grant link must
      keep). 0 when the bot is known to hold no managed role, None when that cannot be told
      (the member record is unreadable, or it holds more than one managed role); a grant
      link is offered only when it is not None (see ``permission_problem_detail``).

    ``need_roles=False`` leaves ``roles`` empty and ``roles_known`` False: the role list is
    still read (the bot's server permissions come from it), only the role facts are not
    built, and a role check that slips in fails closed rather than passing unchecked.
    ``need_channels=False`` skips the channel list read: ``channels_known`` False, so a
    channel check fails open as it does when Discord does not answer.

    Never raises for a Discord failure.
    """
    gid = str(guild_id)
    facts = StaticFacts(guild_id=gid, channels_known=False, roles_known=False)

    bot_id = await _quiet("bot id", gid, discord_cache.bot_id, None)
    roles_raw: List[dict] = await _quiet(
        "role list", gid, lambda: discord_cache.guild_roles_raw(gid), []) or []
    member: Optional[dict] = None
    if bot_id:
        member = await _quiet("bot member record", gid,
                              lambda: discord_cache.guild_member(gid, bot_id), None)
    member_roles: Optional[List[str]] = (
        [str(r) for r in (member.get("roles") or [])] if member is not None else None
    )
    bot_known = bool(bot_id) and bool(roles_raw) and member_roles is not None

    if roles_raw:
        if need_roles:
            facts.roles = {str(r.get("id")): _role_facts(r, gid) for r in roles_raw}
            facts.roles_known = True

    if bot_known:
        facts.server = compute_channel_permissions(gid, roles_raw, bot_id, member_roles, [])
        held_ids = set(member_roles)
        held = [r for r in roles_raw if str(r.get("id")) in held_ids]
        if held:
            facts.top_role = _role_facts(max(held, key=_role_key), gid)
        else:
            everyone = next((r for r in roles_raw if str(r.get("id")) == gid), None)
            facts.top_role = _role_facts(everyone, gid) if everyone is not None else None
        managed = [r for r in held if r.get("managed")]
        if len(managed) == 1:
            facts.self_role = int(managed[0].get("permissions") or 0)
        elif not managed:
            facts.self_role = 0

    if need_channels:
        channels_raw: List[dict] = await _quiet(
            "channel list", gid, lambda: discord_cache.guild_channels_raw(gid), []) or []
        if channels_raw:
            facts.channels_known = True
            for channel in channels_raw:
                cid = str(channel.get("id"))
                if bot_known:
                    facts.channels[cid] = compute_channel_permissions(
                        gid, roles_raw, bot_id, member_roles,
                        channel.get("permission_overwrites") or [],
                    )
                else:
                    facts.channels[cid] = None
    return facts


# -- Reading stored settings ----------------------------------------------------------


def stored_values(manifest: Manifest, doc: Any,
                  overrides: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The manifest's settings (dotted path -> value) read from a guild config document,
    with ``overrides`` (dotted path -> the value about to be saved) laid over them."""
    values = {path: read_path(doc, path) for path in manifest.settings()}
    if overrides:
        values.update(dict(overrides))
    return values


# -- The verdict ----------------------------------------------------------------------


async def check_feature(manifest: Manifest, feature_key: str,
                        values: Optional[Mapping[str, Any]], guild_id: Any, *,
                        old_values: Optional[Mapping[str, Any]] = None,
                        facts: Optional[StaticFacts] = None) -> Verdict:
    """One feature's verdict in one server.

    ``values``: dotted setting path -> value (``stored_values`` builds it). With
    ``old_values`` (what is stored) this is the switch-on check: ``values`` is laid over
    ``old_values`` and the feature is checked only when the save switches it ON
    (``evaluate_switch_on``); without, every need of the feature is checked while it is on
    (``evaluate``). ``facts`` may be passed to reuse one read for several features;
    otherwise ``dashboard_facts`` is read with only what the feature's chain needs.

    A manifest error or an unknown feature key raises (a programming error, not a Discord
    one)."""
    if facts is None:
        chain = manifest.ensure_valid().chain(feature_key)
        facts = await dashboard_facts(
            guild_id,
            need_roles=any(f.roles for f in chain),
            need_channels=any(f.channels for f in chain),
        )
    if old_values is not None:
        return evaluate_switch_on(manifest, feature_key, old_values, values, facts)
    return evaluate(manifest, feature_key, values, facts)


def _item(problem: Problem) -> Dict[str, Any]:
    return {
        "text": problem.text,
        "missing": list(problem.missing),
        "fixable_by_grant": bool(problem.fixable_by_grant),
        "setting": problem.setting,
    }


def permission_problem_detail(verdict: Verdict, *, guild_id: Any, client_id: Any,
                              self_role_perms: Optional[int], message: Optional[str] = None,
                              include_warnings: Optional[bool] = None) -> Dict[str, Any]:
    """The JSON body a refused save answers with (and a page shows warnings from).

    ``grant_url`` is ``verdict.grant_url(...)``: Discord's authorize page for this server,
    requesting the bot role's current permissions plus the ones a problem lacks
    SERVER-WIDE; None when nothing is fixable by a grant, without a client id, or when
    ``self_role_perms`` is None (the bot's role could not be read: a link requesting only
    the missing permissions would REPLACE that role's permissions with them).
    ``include_warnings``: also grant what the warnings lack server-wide. By default only
    when there are no problems, so a refusal's button fixes the refusal and a warnings-only
    detail's button fixes the warnings."""
    if include_warnings is None:
        include_warnings = verdict.ok
    link = None
    if self_role_perms is not None:
        link = verdict.grant_url(client_id, guild_id, self_role_perms,
                                 include_warnings=include_warnings)
    if message is None:
        message = PROBLEM_MESSAGE if not verdict.ok else WARNING_MESSAGE
    return {
        "message": str(message),
        "problems": [_item(p) for p in verdict.problems],
        "warnings": [_item(w) for w in verdict.warnings],
        "grant_url": link,
    }


def raise_for_verdict(verdict: Verdict, *, guild_id: Any, client_id: Any,
                      self_role_perms: Optional[int], message: Optional[str] = None) -> None:
    """Raise ``HTTPException(422)`` carrying ``permission_problem_detail`` when the verdict
    refuses anything; return None when it does not (warnings do not refuse)."""
    if verdict.ok:
        return None
    raise HTTPException(
        status_code=422,
        detail=permission_problem_detail(
            verdict, guild_id=guild_id, client_id=client_id,
            self_role_perms=self_role_perms, message=message,
        ),
    )


async def _client_id() -> Optional[str]:
    return await _quiet("bot id", "-", discord_cache.bot_id, None)


async def detail_for(verdict: Verdict, guild_id: Any, *, facts: Optional[StaticFacts] = None,
                     message: Optional[str] = None,
                     include_warnings: Optional[bool] = None) -> Dict[str, Any]:
    """``permission_problem_detail`` with the client id (``discord_cache.bot_id()``) and
    the bot role's bits (from ``facts``, else read now) filled in."""
    if facts is None:
        facts = await dashboard_facts(guild_id, need_roles=False, need_channels=False)
    return permission_problem_detail(
        verdict, guild_id=str(guild_id), client_id=await _client_id(),
        self_role_perms=facts.self_role, message=message, include_warnings=include_warnings,
    )


async def enforce_feature(manifest: Manifest, feature_key: str,
                          values: Optional[Mapping[str, Any]], guild_id: Any, *,
                          old_values: Optional[Mapping[str, Any]] = None,
                          message: Optional[str] = None) -> Verdict:
    """``check_feature``, then a 422 with the full detail when anything is refused. Returns
    the verdict otherwise, so the caller can answer its warnings
    (``detail_for(verdict, guild_id)``)."""
    chain = manifest.ensure_valid().chain(feature_key)
    facts = await dashboard_facts(
        guild_id,
        need_roles=any(f.roles for f in chain),
        need_channels=any(f.channels for f in chain),
    )
    verdict = await check_feature(manifest, feature_key, values, guild_id,
                                  old_values=old_values, facts=facts)
    if not verdict.ok:
        raise HTTPException(
            status_code=422,
            detail=await detail_for(verdict, guild_id, facts=facts, message=message),
        )
    return verdict


def _setting_features(manifest: Manifest, setting: str,
                      feature_key: Optional[str]) -> List[Any]:
    """Every feature an ``evaluate_setting`` of ``setting`` may evaluate: ``feature_key``'s
    chain, and the chain of every feature that reads ``setting``."""
    involved: Dict[str, Any] = {}
    keys = [feature_key] if feature_key is not None else []
    for key in manifest.features:
        if any(setting in item.settings() for item in manifest.chain(key)):
            keys.append(key)
    for key in keys:
        for item in manifest.chain(key):
            involved.setdefault(item.key, item)
    return list(involved.values())


async def enforce_setting(manifest: Manifest, setting: str,
                          values: Optional[Mapping[str, Any]], guild_id: Any, *,
                          feature_key: Optional[str] = None,
                          message: Optional[str] = None) -> Verdict:
    """The check for ONE changed picker setting: the core's ``evaluate_setting`` over one
    facts read (sized to what the involved features need), then a 422 with the full detail
    when anything is refused. Returns the verdict otherwise, so the caller can answer its
    warnings (``detail_for(verdict, guild_id)``).

    ``values`` is ``stored_values(manifest, doc, overrides={setting: new value})``.
    ``feature_key`` is the feature the setting belongs to: its needs on this setting are
    checked as if it were switched on, so an unusable channel or role is refused at once
    whatever its switch says; any other feature reading the setting adds its needs only
    while it is on. A manifest error or an unknown feature key raises."""
    manifest.ensure_valid()
    involved = _setting_features(manifest, setting, feature_key)
    facts = await dashboard_facts(
        guild_id,
        need_roles=any(f.roles for f in involved),
        need_channels=any(f.channels for f in involved),
    )
    verdict = evaluate_setting(manifest, setting, values, facts, feature_key=feature_key)
    if not verdict.ok:
        raise HTTPException(
            status_code=422,
            detail=await detail_for(verdict, guild_id, facts=facts, message=message),
        )
    return verdict


# -- Several checks, one answer -----------------------------------------------------------

#: One changed picker setting for ``check_settings``: (dotted setting, the values to judge
#: it with, the feature it belongs to or None), the arguments of ``enforce_setting``.
SettingCheck = Tuple[str, Optional[Mapping[str, Any]], Optional[str]]
#: One switch for ``check_settings``: (feature key, the values once the save lands, the
#: values as stored), the arguments of ``enforce_feature`` with ``old_values``.
SwitchCheck = Tuple[str, Optional[Mapping[str, Any]], Optional[Mapping[str, Any]]]


def _checks_need(manifest: Manifest, settings: List[SettingCheck],
                 switches: List[SwitchCheck]) -> Tuple[bool, bool]:
    """Whether any feature the checks may evaluate needs the role list, and the channel
    list (so one facts read covers every check, and reads no more than they need)."""
    involved: Dict[str, Any] = {}
    for setting, _values, feature_key in settings:
        for item in _setting_features(manifest, setting, feature_key):
            involved.setdefault(item.key, item)
    for feature_key, _values, _old in switches:
        for item in manifest.chain(feature_key):
            involved.setdefault(item.key, item)
    features = list(involved.values())
    return any(f.roles for f in features), any(f.channels for f in features)


async def check_settings(manifest: Manifest, guild_id: Any, *,
                         settings: Iterable[SettingCheck] = (),
                         switches: Iterable[SwitchCheck] = (),
                         facts: Optional[StaticFacts] = None) -> Verdict:
    """Every check of one save as ONE verdict (2026-12-20, owner approved): each changed
    picker setting through the core's ``evaluate_setting`` (as ``enforce_setting``), each
    switch going on through ``evaluate_switch_on`` (as ``enforce_feature`` with
    ``old_values``), over ONE facts read sized to what all of them need (``facts`` may be
    passed instead). The verdicts are merged in the order given, settings first, each
    problem and warning text once (``Verdict.merge``), so the grant link of the result
    covers every permission any of them lacks server-wide. No checks: an empty verdict,
    and nothing is read. A manifest error or an unknown feature key raises."""
    setting_checks = list(settings)
    switch_checks = list(switches)
    manifest.ensure_valid()
    if not setting_checks and not switch_checks:
        return Verdict()
    if facts is None:
        need_roles, need_channels = _checks_need(manifest, setting_checks, switch_checks)
        facts = await dashboard_facts(guild_id, need_roles=need_roles,
                                      need_channels=need_channels)
    verdicts = [
        evaluate_setting(manifest, setting, values, facts, feature_key=feature_key)
        for setting, values, feature_key in setting_checks
    ]
    verdicts += [
        evaluate_switch_on(manifest, feature_key, old_values, values, facts)
        for feature_key, values, old_values in switch_checks
    ]
    return Verdict.merge(*verdicts)


def own_problem(text: str, *, setting: Optional[str] = None, feature: str = "") -> Problem:
    """A refusal the bot's own code found (not a permission, so nothing to grant), in the
    shape ``enforce_settings`` lists it in the same 422 as the permission problems."""
    return Problem(text=str(text), missing=(), scope="unknown", fixable_by_grant=False,
                   feature=str(feature), setting=setting)


async def enforce_settings(manifest: Manifest, guild_id: Any, *,
                           settings: Iterable[SettingCheck] = (),
                           switches: Iterable[SwitchCheck] = (),
                           own_problems: Iterable[Problem] = (),
                           message: Any = None) -> Verdict:
    """``check_settings``, then ONE 422 listing every problem of the save when anything is
    refused: ``own_problems`` first (the bot's own refusals of the same save, built with
    ``own_problem``), then every permission problem, each text once, with one
    ``grant_url`` covering every permission lacking server-wide. Returns the merged verdict
    otherwise, so the caller can answer its warnings (``detail_for(verdict, guild_id)``).

    ``message``: the 422 message, a string or a callable taking the merged verdict (so a
    bot can title a refusal by what it is about); None is ``PROBLEM_MESSAGE``. One facts
    read covers the checks and the detail. A save that refused several things used to
    stop at the first ``enforce_setting`` refusal; this lists them all."""
    setting_checks = list(settings)
    switch_checks = list(switches)
    manifest.ensure_valid()
    facts: Optional[StaticFacts] = None
    if setting_checks or switch_checks:
        need_roles, need_channels = _checks_need(manifest, setting_checks, switch_checks)
        facts = await dashboard_facts(guild_id, need_roles=need_roles,
                                      need_channels=need_channels)
    checked = await check_settings(manifest, guild_id, settings=setting_checks,
                                   switches=switch_checks, facts=facts)
    verdict = Verdict.merge(Verdict(problems=tuple(own_problems)), checked)
    if not verdict.ok:
        text = message(verdict) if callable(message) else message
        raise HTTPException(
            status_code=422,
            detail=await detail_for(verdict, guild_id, facts=facts, message=text),
        )
    return verdict


# -- Open incidents ---------------------------------------------------------------------

#: The most incident records one read returns from a raw collection.
INCIDENTS_READ_LIMIT = 100


class _IncidentsReader:
    """What the incidents route reads the collection through: ``find_many`` and nothing
    else, so the route can never write. The engine ``CollectionManager`` (anything whose
    class has ``find_many``) is read through its own ``find_many``, as before; a raw async
    pymongo (or motor) collection through ``find(query).limit(INCIDENTS_READ_LIMIT)``.
    The class is asked, not the instance: a pymongo collection answers any attribute name
    with a sub-collection. ``PermissionIncidents.open_for`` catches a failed read."""

    __slots__ = ("_source",)

    def __init__(self, source: Any):
        self._source = source

    async def find_many(self, query: Mapping[str, Any]) -> List[Dict[str, Any]]:
        if callable(getattr(type(self._source), "find_many", None)):
            return list(await self._source.find_many(query) or [])
        cursor = self._source.find(dict(query)).limit(INCIDENTS_READ_LIMIT)
        return [doc async for doc in cursor]


def _feature_label(manifest: Optional[Manifest], key: str) -> str:
    try:
        feature = manifest.features.get(key) if manifest is not None else None
    except Exception:
        feature = None
    label = getattr(feature, "label", None)
    return str(label) if label else key


def _as_int(raw: Any) -> Optional[int]:
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _names(raw: Any) -> List[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(n) for n in raw if isinstance(n, str)]


def _lacking_now(server: Optional[int], names: Iterable[str]) -> List[str]:
    """The known permission names the bot lacks server-wide NOW, in order; nothing when
    its server permissions could not be read (a grant is offered only for a known gap)."""
    if server is None:
        return []
    return [n for n in dict.fromkeys(names) if is_known(n) and not has(server, n)]


def _record_target(record: Mapping[str, Any]) -> Optional[str]:
    """The target of an incident record (a per-target feature's, 2026-12-21), or None."""
    raw = record.get("target")
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    return text or None


def make_permission_router(*, guild_admin: Callable[..., Any],
                           incidents_collection: Callable[[], Any],
                           manifest_getter: Callable[[], Manifest]) -> APIRouter:
    """``GET /guilds/{guild_id}/permission-incidents``, gated by the bot's admin READ gate.

    ``guild_admin`` is the bot's dependency that takes the ``guild_id`` path parameter and
    refuses anyone who is not an admin of that server (a read route: the cached gate is
    right). ``incidents_collection()`` returns the bot's ``PermissionIncidents`` collection:
    the engine ``CollectionManager``, or (2026-12-20) the raw async pymongo collection a
    dashboard reaches Mongo through, read at most ``INCIDENTS_READ_LIMIT`` records at a
    time. Either way the route reads it through ``find_many`` only (``_IncidentsReader``),
    never writes. ``manifest_getter()`` returns the bot's ``MANIFEST``.

    Answers ``{"incidents": [...], "grant_url": str | None}``, newest first. Each incident
    is ``{feature, label, text, missing, last_seen, count, fixable_by_grant}``: ``label``
    is the manifest feature's label (the key when the manifest has no such feature),
    ``fixable_by_grant`` whether any of its names is still missing server-wide. The one
    ``grant_url`` covers every name the bot STILL lacks server-wide, read again now, so a
    permission granted since is not offered again; None when nothing is lacking, the
    bot's permissions or role cannot be read, or there is no client id. Nothing else of
    the stored record (its id, the call-site note, timestamps other than ``last_seen``)
    is sent.

    A target's record (a ``per_target`` feature, 2026-12-21: one record per role a role
    button hands out) also carries ``target`` (the role id, text) and ``target_name``
    (the role's name, None when the role is gone or the role list cannot be read), so a
    dashboard can show each target on its own. Every other record has neither key. The
    route still only reads: a gone target's record stays until the panel closes it."""
    router = APIRouter(tags=["permissions"])

    @router.get("/guilds/{guild_id}/permission-incidents")
    async def permission_incidents(guild_id: str, _session: dict = Depends(guild_admin)) -> dict:
        gid = str(guild_id)
        try:
            collection = incidents_collection()
        except Exception as exc:
            logger.warning("Permission incidents collection unavailable (%s)", type(exc).__name__)
            return {"incidents": [], "grant_url": None}
        records = await PermissionIncidents(_IncidentsReader(collection)).open_for(gid)
        try:
            manifest = manifest_getter()
        except Exception as exc:
            logger.warning("Permission manifest unavailable (%s)", type(exc).__name__)
            manifest = None

        # A target's record (a per-target feature, 2026-12-21) names its role, read from
        # the same role list the bot's permissions come from (no extra request).
        targeted = any(isinstance(r, Mapping) and _record_target(r) is not None for r in records)
        facts = await dashboard_facts(gid, need_roles=targeted, need_channels=False)
        entries: List[Dict[str, Any]] = []
        lacking: List[str] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            key = str(record.get("feature") or "")
            if not key:
                continue
            missing = _names(record.get("missing"))
            still = _lacking_now(facts.server, missing)
            lacking += still
            entry = {
                "feature": key,
                "label": _feature_label(manifest, key),
                "text": str(record.get("text") or ""),
                "missing": missing,
                "last_seen": _as_int(record.get("last_seen")),
                "count": _as_int(record.get("count")) or 0,
                "fixable_by_grant": bool(still),
            }
            target = _record_target(record)
            if target is not None:
                role = facts.roles.get(target) if facts.roles_known else None
                entry["target"] = target
                entry["target_name"] = role.name if role is not None else None
            entries.append(entry)
        entries.sort(key=lambda e: e["last_seen"] or 0, reverse=True)

        link = None
        if lacking and facts.self_role is not None:
            link = grant_url(await _client_id(), gid, facts.self_role, lacking)
        return {"incidents": entries, "grant_url": link}

    return router


__all__ = [
    "GRANT_LINK_SENTENCE",
    "INCIDENTS_READ_LIMIT",
    "PROBLEM_MESSAGE",
    "SettingCheck",
    "SwitchCheck",
    "WARNING_MESSAGE",
    "check_feature",
    "check_settings",
    "dashboard_facts",
    "detail_for",
    "enforce_feature",
    "enforce_setting",
    "enforce_settings",
    "make_permission_router",
    "own_problem",
    "permission_problem_detail",
    "raise_for_verdict",
    "stored_values",
]
