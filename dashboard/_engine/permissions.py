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
- ``add_permission_warnings_route(router, ...)`` (2026-12-22, round D2a): registers
  ``GET /guilds/{guild_id}/permission-warnings?features=`` on the bot's router (the
  warnings of the features named that are on) and returns its endpoint; ``warnings_detail(guild_id, *verdicts)`` the same detail for a save
  that went through. The save's values, judging, foreign id checks and Manage Server
  re-ask are in ``permission_save.py``.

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
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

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
    evaluate_action,
    evaluate_locks,
    evaluate_required,
    evaluate_setting,
    evaluate_switch_on,
    evaluate_switch_ready,
    grant_url,
    has,
    ids_changed,
    is_known,
    locked_changes,
    read_ids,
    read_path,
    required_clears,
    switch_ready_causes,
    switched_on_path,
    without_saved_causes,
)

logger = logging.getLogger("dashboard.permissions")

#: The 422 ``message`` when nothing more specific is given.
PROBLEM_MESSAGE = "The bot cannot do this yet."
#: The ``message`` of a detail that carries only warnings.
WARNING_MESSAGE = "The bot can do this, but not all of it yet."
#: The ``message`` for a feature that is on while the bot cannot honour a saved setting of
#: it (2026-12-27, manifests declaring ``saved_never_blocks``: nothing refused it).
SWITCHED_ON_MESSAGE = "This is on, but the bot cannot do it yet."
#: The 422 ``message`` when every problem is about a setting that grants access (a
#: ``grant_access`` role need, such as Panel Access Roles): the title the admin panel gives
#: the same refusal (``admin_engine/permission_checks.ACCESS_ROLE_SAVE_TITLE``).
ACCESS_ROLE_MESSAGE = "Invalid Selection"
#: The 422 ``message`` when every problem comes from a switch going on in the save (its
#: switch-on check, or a ``Required`` setting left unset): the title the admin panel gives
#: the same refusal (2026-12-21, "Cannot Enable" in ``admin_engine/permission_checks``).
ENABLE_MESSAGE = "Cannot Enable"
#: The 422 ``message`` when every problem is a locked setting changed while its feature is
#: off (round E1, 2026-12-22, a manifest ``SettingsLock``): the title the admin panel gives
#: the same refusal (``admin_engine/permission_checks.LOCKED_TITLE``).
LOCKED_MESSAGE = "Setting Locked"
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


# -- Which features a save switches on (2026-12-21, owner ruling "no drift") ---------------


def switch_paths(manifest: Manifest) -> List[str]:
    """Every switch path of the manifest, in manifest order, each once: each feature's
    ``when`` switches, then its ``rechecked_by`` paths. A dashboard resolves these (as
    booleans, as the panel's ``PERMISSION_VALUES`` does) into the values ``switch_checks``
    reads; a ``rechecked_by`` path is not in ``Manifest.settings()``."""
    paths: List[str] = []
    for feature in manifest.features.values():
        paths += [switch.path for switch in feature.when]
        paths += list(feature.rechecked_by)
    return list(dict.fromkeys(paths))


def nothing_to_check(manifest: Manifest, feature_key: str,
                     values: Optional[Mapping[str, Any]]) -> bool:
    """True when switching ``feature_key`` on has nothing to ask Discord: no feature of
    its chain needs a server-wide permission (optional ones included), and none of the
    channels or roles they read holds an id in ``values`` (TheHost's Powerups and
    Leaderboards always; a feature with nothing picked yet). Its verdict would be empty,
    so ``switch_checks`` leaves it out and no Discord read is made for it."""
    values = values or {}
    for item in manifest.chain(feature_key):
        if item.server or item.optional_server:
            return False
        for need in (*item.channels, *item.roles):
            if read_ids(values.get(need.setting), need.ids):
                return False
    return True


def _covered_by_settings(manifest: Manifest, feature_key: str, after: Mapping[str, Any],
                         judged: Mapping[str, Any]) -> bool:
    """True when the setting checks of the same save already judge everything the switch
    check of ``feature_key`` would: no feature of its chain has a server need, and every
    channel and role setting the chain reads is judged in full (the judged ids are the
    ids it holds once the save lands). Such a feature is on in each setting check's
    values, so ``evaluate_setting`` already says its problems on those settings, in the
    setting's own words (a declared ``Refusal``) and merged per channel; a switch check
    would only say them again (TheCodex: the Announcement Channel picked in the same
    save that switches Auto-Delete Threads on)."""
    needs: Dict[str, str] = {}
    for item in manifest.chain(feature_key):
        if item.server or item.optional_server:
            return False
        for need in (*item.channels, *item.roles):
            needs.setdefault(need.setting, need.ids)
    if not needs:
        return False
    for setting, mode in needs.items():
        if setting not in judged:
            return False
        if set(read_ids(judged[setting], mode)) != set(read_ids(after.get(setting), mode)):
            return False
    return True


def switch_checks(manifest: Manifest, before: Optional[Mapping[str, Any]],
                  after: Optional[Mapping[str, Any]], *,
                  paths: Optional[Iterable[str]] = None,
                  judged: Optional[Mapping[str, Any]] = None) -> List[SwitchCheck]:
    """The switch checks of one save, from the manifest (2026-12-21): which features it
    switches on, as ``check_settings`` / ``enforce_settings`` take them, each
    ``(feature key, after, before)``, each feature once, in manifest order.

    ``before`` / ``after``: the resolved values (dotted path -> value) as stored and as
    they stand once the save lands, every ``switch_paths`` path among them. A switch path
    counts when it goes from off (``before``) to on (``after``), read as
    ``Manifest.path_switch``; ``paths`` limits the switch paths looked at (a dashboard
    that checks one config section at a time). For each such path every feature it
    starts (``Manifest.switch_check_features``, the panel's ``permission_switch`` list):

    - a feature with ``when`` switches is checked when it goes from off to on
      (``evaluate_switch_on``'s rule), so a New Members extension while Processing stays
      off needs nothing;
    - a feature whose OWN switch ``path`` is (the last of two or more ``when`` switches,
      a sub-switch such as Auto-Kick New Accounts) is checked on its own needs even while
      its master stays off, with its earlier switches read as on (round E3, 2026-12-22,
      the panel's ``evaluate_switch_path_on`` and readiness agreeing: owner rule "a
      switch is judged on its own needs even while its master is off"); its check then
      carries those forced values;
    - a ``rechecked_by`` feature (no switch of its own) is evaluated whole;
    - left out when there is nothing to ask Discord (``nothing_to_check``), and, with
      ``judged`` (setting -> the value its setting check of the same save judges), when
      those setting checks already cover it (``_covered_by_settings``)."""
    manifest.ensure_valid()
    before = dict(before or {})
    after = dict(after or {})
    wanted = None if paths is None else set(paths)
    found: Dict[str, Mapping[str, Any]] = {}
    for path in switch_paths(manifest):
        if wanted is not None and path not in wanted:
            continue
        switch = manifest.path_switch(path)
        if not switch.is_on(after.get(path)) or switch.is_on(before.get(path)):
            continue
        for key in manifest.switch_check_features(path):
            feature = manifest.feature(key)
            if key in found:
                continue
            judged_after = after
            if (len(feature.when) > 1 and feature.when[-1].path == path
                    and not feature.is_on(after)):
                # Round E3: a sub-switch going on while its master stays off.
                judged_after = dict(after)
                for own in feature.when:
                    judged_after[own.path] = own.on[0]
            if feature.when and (feature.is_on(before) or not feature.is_on(judged_after)):
                continue
            if nothing_to_check(manifest, key, judged_after):
                continue
            if judged and _covered_by_settings(manifest, key, judged_after, judged):
                continue
            found[key] = judged_after
    order = list(manifest.features)
    return [(key, found[key], before) for key in sorted(found, key=order.index)]


def refusal_message(manifest: Manifest, verdict: Verdict, *,
                    enabling: Iterable[str] = ()) -> str:
    """The 422 ``message`` of a refused save, the title the admin panel gives the same
    refusal (2026-12-21, one engine rule instead of a copy in each bot):

    - every problem worded by the same declared ``Refusal`` with a title (TheCodex's
      Auto-Delete Threads on the Announcement Channel): that title;
    - every problem about a setting that grants access (a ``grant_access`` role need,
      Panel Access Roles): ``ACCESS_ROLE_MESSAGE``, "Invalid Selection";
    - every problem's text in ``enabling`` (the texts only the save's switch checks and
      ``Required`` settings found; ``enforce_settings`` passes them): ``ENABLE_MESSAGE``,
      "Cannot Enable", as the panel titles a refused switch (2026-12-21). A save also
      refused for anything else (a changed setting's own problem, even one a switch
      check says too, or the bot's own refusal) keeps ``PROBLEM_MESSAGE``;
    - anything else: ``PROBLEM_MESSAGE``."""
    problems = list(verdict.problems)
    if not problems:
        return PROBLEM_MESSAGE
    titles = {getattr(p, "title", None) for p in problems}
    if len(titles) == 1 and None not in titles:
        title = titles.pop()
        if title:
            return str(title)
    access = {
        need.setting for feature in manifest.features.values()
        for need in feature.roles if need.use == "grant_access"
    }
    if all(p.setting in access for p in problems):
        return ACCESS_ROLE_MESSAGE
    enabling = set(enabling)
    if enabling and all(p.text in enabling for p in problems):
        return ENABLE_MESSAGE
    return PROBLEM_MESSAGE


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
    and nothing is read. A manifest error or an unknown feature key raises.

    A switch check of a feature with no ``when`` switch of its own (2026-12-21) is a
    ``rechecked_by`` feature whose switch is going on (``switch_checks`` lists one only
    then): it is evaluated whole over ``values``, as the panel's ``evaluate_switch_path_on``
    does. Before, such a check was always an empty verdict; no bot passed one."""
    setting_checks = list(settings)
    switch_list = list(switches)
    manifest.ensure_valid()
    if not setting_checks and not switch_list:
        return Verdict()
    if facts is None:
        need_roles, need_channels = _checks_need(manifest, setting_checks, switch_list)
        facts = await dashboard_facts(guild_id, need_roles=need_roles,
                                      need_channels=need_channels)
    verdicts = [
        evaluate_setting(manifest, setting, values, facts, feature_key=feature_key)
        for setting, values, feature_key in setting_checks
    ]
    # Round F2 (2026-12-23): a manifest declaring ``saved_never_blocks`` never refuses a
    # switch for what a saved setting causes (the panel's ``evaluate_switch_path_on`` agrees);
    # those problems come back as the verdict's warnings, so the save answers them as its
    # ``permission_warnings``. Unchanged for any other manifest.
    for feature_key, values, old_values in switch_list:
        if manifest.feature(feature_key).when:
            verdicts.append(evaluate_switch_on(manifest, feature_key, old_values, values, facts,
                                               saved_as_warnings=True))
        else:
            verdicts.append(without_saved_causes(
                manifest, switched_on_path(manifest, feature_key, old_values, values),
                feature_key, evaluate(manifest, feature_key, values, facts), values,
                as_warnings=True))
    return Verdict.merge(*verdicts)


def own_problem(text: str, *, setting: Optional[str] = None, feature: str = "") -> Problem:
    """A refusal the bot's own code found (not a permission, so nothing to grant), in the
    shape ``enforce_settings`` lists it in the same 422 as the permission problems."""
    return Problem(text=str(text), missing=(), scope="unknown", fixable_by_grant=False,
                   feature=str(feature), setting=setting)


def _required_problems(manifest: Manifest, before: Mapping[str, Any], after: Mapping[str, Any],
                       paths: Optional[Iterable[str]]) -> Tuple[Problem, ...]:
    """The core's ``evaluate_required`` over one save: a switch going on while a setting
    it needs is unset (TheCodex's Whitelist System with no Whitelist Role). With ``paths``,
    a switch outside them is read as already where the save leaves it, so only those
    switches can be refused (a dashboard checking one section at a time)."""
    old = dict(before)
    if paths is not None:
        wanted = set(paths)
        for path in switch_paths(manifest):
            if path not in wanted:
                old[path] = after.get(path)
    return evaluate_required(manifest, old, after).problems


async def enforce_settings(manifest: Manifest, guild_id: Any, *,
                           settings: Iterable[SettingCheck] = (),
                           switches: Iterable[SwitchCheck] = (),
                           own_problems: Iterable[Problem] = (),
                           message: Any = None,
                           switched: Optional[Tuple[Mapping[str, Any], Mapping[str, Any]]] = None,
                           switch_paths_only: Optional[Iterable[str]] = None) -> Verdict:
    """``check_settings``, then ONE 422 listing every problem of the save when anything is
    refused: ``own_problems`` first (the bot's own refusals of the same save, built with
    ``own_problem``), then every permission problem, each text once, with one
    ``grant_url`` covering every permission lacking server-wide. Returns the merged verdict
    otherwise, so the caller can answer its warnings (``detail_for(verdict, guild_id)``).

    ``message``: the 422 message, a string or a callable taking the merged verdict (so a
    bot can title a refusal by what it is about); None is ``refusal_message`` (2026-12-21:
    the panel's title for the same refusal; before, always ``PROBLEM_MESSAGE``, which it
    still is for anything but a declared title, an access-role setting, or a refusal made
    only of the save's switch checks and ``Required`` settings, "Cannot Enable"). One facts read
    covers the checks and the detail. A save that refused several things used to stop at
    the first ``enforce_setting`` refusal; this lists them all.

    ``switched=(before, after)`` (2026-12-21, owner ruling "no drift"): the save's switch
    checks come from the manifest (``switch_checks``, with the setting checks as
    ``judged``) instead of a table in the bot, added after ``switches``, and a switch
    going on while a ``Required`` setting is unset is refused (``evaluate_required``,
    listed after ``own_problems`` and before every permission problem, as the panel puts
    it in front). ``switch_paths_only`` limits both to those switch paths. Without
    ``switched`` nothing of this runs, as before.

    With ``switched`` (round E1, 2026-12-22), a change to a setting a manifest
    ``SettingsLock`` covers while its master switch is off as stored and after the save is
    refused too (``evaluate_locks``, listed first, plain text, nothing to grant); a refusal
    made only of those is titled ``LOCKED_MESSAGE``. ``before`` / ``after`` must then
    hold the lock paths (``permission_save.permission_values`` includes them). A manifest
    without ``locks`` refuses nothing more.

    Round E3 (2026-12-22, "no dead ends"): the lock refuses setting or changing, never a
    reduction (a sub-switch saved off, a setting cleared, entries removed), and only a
    save that leaves the master switch ON may change its settings (the core's
    ``locked_changes``). A change the lock refuses is not judged further: its setting
    check is dropped and the switch checks and ``Required`` read it as stored, so the 422
    never mixes the lock line with a permission problem or a grant link for a change the
    admin cannot make anyway."""
    setting_checks = list(settings)
    switch_list = list(switches)
    required: Tuple[Problem, ...] = ()
    locked: Tuple[Problem, ...] = ()
    manifest.ensure_valid()
    if switched is not None:
        before, after = dict(switched[0] or {}), dict(switched[1] or {})
        # Round E1 (2026-12-22): a locked setting changed while its feature stays off
        # (``SettingsLock``, the core's ``evaluate_locks``), listed first. Nothing for a
        # manifest without ``locks``.
        locked = evaluate_locks(manifest, before, after).problems
        refused = [path for path, _lock in locked_changes(manifest, before, after)]
        if refused:
            # Round E3: what the lock refuses is read as stored by every other check.
            def _refused(setting: str) -> bool:
                return any(setting == p or setting.startswith(p + ".") or p.startswith(setting + ".")
                           for p in refused)

            after = dict(after)
            for path in refused:
                after[path] = before.get(path)
            setting_checks = [check for check in setting_checks if not _refused(check[0])]
        judged = {setting: (values or {}).get(setting) for setting, values, _key in setting_checks}
        listed = {key for key, _values, _old in switch_list}
        switch_list += [check for check in switch_checks(
            manifest, before, after, paths=switch_paths_only, judged=judged)
            if check[0] not in listed]
        required = _required_problems(manifest, before, after, switch_paths_only)
    facts: Optional[StaticFacts] = None
    if setting_checks or switch_list:
        need_roles, need_channels = _checks_need(manifest, setting_checks, switch_list)
        facts = await dashboard_facts(guild_id, need_roles=need_roles,
                                      need_channels=need_channels)
    checked = await check_settings(manifest, guild_id, settings=setting_checks,
                                   switches=switch_list, facts=facts)
    verdict = Verdict.merge(
        Verdict(problems=tuple(locked) + tuple(own_problems) + tuple(required)), checked)
    if not verdict.ok:
        text = message(verdict) if callable(message) else message
        if text is None and locked and {p.text for p in verdict.problems} <= {p.text for p in locked}:
            text = LOCKED_MESSAGE
        if text is None:
            # The texts only the switch checks and the Required settings found
            # (2026-12-21): a refusal made only of them is titled as the panel titles a
            # refused switch. A text a changed setting's own check says too stays that
            # setting's, so such a save keeps the message it always had.
            enabling = [p.text for p in required]
            if switch_list:
                switched_on = await check_settings(manifest, guild_id, switches=switch_list,
                                                   facts=facts)
                said = await check_settings(manifest, guild_id, settings=setting_checks,
                                            facts=facts)
                own = {p.text for p in said.problems}
                enabling += [p.text for p in switched_on.problems if p.text not in own]
            # A lock problem never changes the title the save's other problems give.
            lock_texts = {p.text for p in locked}
            text = refusal_message(
                manifest,
                Verdict(problems=tuple(p for p in verdict.problems if p.text not in lock_texts),
                        warnings=verdict.warnings),
                enabling=enabling,
            )
        if facts is None and locked and {p.text for p in verdict.problems} <= {p.text for p in locked}:
            # Only locks (round E1): nothing a grant fixes, so nothing is read from Discord.
            detail = permission_problem_detail(verdict, guild_id=str(guild_id), client_id=None,
                                               self_role_perms=None, message=text)
        else:
            detail = await detail_for(verdict, guild_id, facts=facts, message=text)
        raise HTTPException(status_code=422, detail=detail)
    return verdict


# -- A clear that switches a feature off (2026-12-21, owner ruling) -----------------------


def required_clear_patch(manifest: Manifest, before: Optional[Mapping[str, Any]],
                         after: Optional[Mapping[str, Any]], *,
                         off_value: Any = False) -> Tuple[Dict[str, Any], List[str]]:
    """The switches a save must also turn off because it clears a setting they need
    (the core's ``required_clears``, for a ``Required(clear_turns_off=True)``; TheCodex's
    Whitelist Role, owner ruling "clear it and turn the system off"), and what to tell
    the admin.

    ``before`` / ``after``: the resolved values (dotted path -> value) as stored and as
    they stand once the save lands, the ``Required`` settings and their switches among
    them. Returns ``(patch, notices)``: each switch path to switch off mapped to
    ``off_value`` (False: a dashboard stores its switches as booleans), for the bot to
    add to the same write, and one plain-words notice per cleared setting
    (``REQUIRED_CLEARED_TEXT``) for the save's answer. Written with the save, the switch
    saved off closes its incidents through ``clear_incidents_after_save`` as any switch
    saved off does. ``({}, [])`` for a manifest with no such declaration, so a bot that
    calls this without declaring one saves exactly as before."""
    patch: Dict[str, Any] = {}
    notices: List[str] = []
    for cleared in required_clears(manifest, before, after):
        for path in cleared.switches:
            patch[path] = off_value
        notices.append(cleared.text(bold=False))
    return patch, notices


# -- Roles named outside the settings (2026-12-21) -----------------------------------------


async def check_action_roles(manifest: Manifest, feature_key: str, role_ids: Iterable[Any],
                             guild_id: Any, *, role_use: str = "assign",
                             facts: Optional[StaticFacts] = None) -> Verdict:
    """The runtime guard's own check (``evaluate_action``) of every role in ``role_ids``
    as ``feature_key`` would use it, over one facts read, merged (each text once, in the
    order given). For roles a feature acts on that live outside the guild config, such as
    the role buttons of TheCodex's uploaded Info Board and Guide (``per_target``
    features), so a save of that content is refused for exactly what the bot would be
    refused when a member presses the button: for "assign", Manage Roles, @everyone, an
    integration-managed role, a role at or above the bot's top role and a dangerous role,
    and the role list, the bot's permissions or its place unreadable (fails CLOSED). A
    role id that is not in the server is skipped (the caller keeps its own check). No
    role ids: an empty verdict and nothing is read."""
    ids = list(dict.fromkeys(str(r) for r in role_ids if r not in (None, "")))
    manifest.ensure_valid()
    if not ids:
        return Verdict()
    if facts is None:
        chain = manifest.chain(feature_key)
        facts = await dashboard_facts(guild_id, need_roles=True,
                                      need_channels=any(f.channels for f in chain))
    return Verdict.merge(*(evaluate_action(manifest, feature_key, facts, role_id=rid,
                                           role_use=role_use) for rid in ids))


async def enforce_action_roles(manifest: Manifest, feature_key: str, role_ids: Iterable[Any],
                               guild_id: Any, *, role_use: str = "assign",
                               message: Any = None) -> Verdict:
    """``check_action_roles``, then ONE 422 with the full detail (every problem, each text
    once, the Grant permissions link for what is missing server-wide) when anything is
    refused. Returns the verdict otherwise. ``message`` as ``enforce_settings``'s."""
    ids = list(dict.fromkeys(str(r) for r in role_ids if r not in (None, "")))
    if not ids:
        return Verdict()
    chain = manifest.ensure_valid().chain(feature_key)
    facts = await dashboard_facts(guild_id, need_roles=True,
                                  need_channels=any(f.channels for f in chain))
    verdict = await check_action_roles(manifest, feature_key, ids, guild_id,
                                       role_use=role_use, facts=facts)
    if not verdict.ok:
        text = message(verdict) if callable(message) else message
        if text is None:
            text = refusal_message(manifest, verdict)
        raise HTTPException(
            status_code=422,
            detail=await detail_for(verdict, guild_id, facts=facts, message=text),
        )
    return verdict


# -- Incidents a save closes (2026-12-21, owner ruling "no drift") -----------------------


def incidents_cleared_by_save(manifest: Manifest, before: Any,
                              patch: Mapping[str, Any]) -> List[str]:
    """The features whose runtime incidents a settings save that went through closes, in
    the order the patch names them, each once (the panel's after-save rules, from the
    manifest):

    - a role or channel setting whose ids CHANGED (``ids_changed``, as sets: a reorder,
      or an int against its string, is no change): ``Manifest.incidents_cleared_by_setting``
      (channels by owner ruling R2, 2026-12-21);
    - a switch saved off: ``Manifest.incidents_cleared_by_switch`` (minus
      ``keep_incident_when_off``).

    ``before`` is the guild config document as stored (nested; None for none), read with
    ``read_path``; ``patch`` maps each dotted path the save wrote to its new value."""
    manifest.ensure_valid()
    keys: List[str] = []
    for path, value in (patch or {}).items():
        path = str(path)
        found = list(manifest.incidents_cleared_by_switch(path, value))
        setting_features = manifest.incidents_cleared_by_setting(path)
        if setting_features and ids_changed(read_path(before, path), value, manifest.ids_mode(path)):
            found += setting_features
        for key in found:
            if key not in keys:
                keys.append(key)
    return keys


async def clear_incidents_after_save(manifest: Manifest, guild_id: Any, *, before: Any,
                                     patch: Mapping[str, Any],
                                     incidents_collection: Callable[[], Any]) -> List[str]:
    """Close the incidents ``incidents_cleared_by_save`` names, after a save that went
    through: a ``per_target`` feature every target's record at once (one ``delete_many``
    by server and feature, ``PermissionIncidents.clear_every_target``), any other its one
    record (one ``delete_one`` by ``_id``, ``PermissionIncidents.clear``).

    ``incidents_collection()`` returns the dashboard's incidents collection: the raw async
    pymongo collection or the engine ``CollectionManager`` (as ``make_permission_router``
    takes it). A collection that cannot be had or a write that fails is logged by type only
    and never fails the save (``PermissionIncidents`` never raises). Returns the feature
    keys a clear was attempted for."""
    keys = incidents_cleared_by_save(manifest, before, patch)
    if not keys:
        return []
    gid = str(guild_id)
    try:
        store = PermissionIncidents(incidents_collection())
    except Exception as exc:
        logger.warning("Permission incidents collection unavailable for a clear (%s) guild=%s",
                       type(exc).__name__, gid)
        return []
    for key in keys:
        if manifest.is_per_target(key):
            await store.clear_every_target(gid, key)
        else:
            await store.clear(gid, key)
    return keys


async def clear_absent_target_incidents(manifest: Manifest, guild_id: Any, feature_key: str,
                                        present: Iterable[Any], *,
                                        incidents_collection: Callable[[], Any]) -> bool:
    """After a save that went through (2026-12-21, B12, opt-in): close the incidents of a
    ``per_target`` feature's targets the saved content no longer has (the role buttons a
    guide or board save dropped), as the panel's page does when drawn. ``present`` is
    every target the saved content still has; one ``delete_many``
    (``PermissionIncidents.clear_targets_except``). A feature that is not ``per_target``
    is left alone (False). Never raises and never fails the save."""
    try:
        if not manifest.is_per_target(feature_key):
            return False
    except Exception:
        return False
    gid = str(guild_id)
    try:
        store = PermissionIncidents(incidents_collection())
    except Exception as exc:
        logger.warning("Permission incidents collection unavailable for a clear (%s) guild=%s",
                       type(exc).__name__, gid)
        return False
    return await store.clear_targets_except(gid, feature_key, list(present or ()))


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


def _failed_elsewhere(record: Mapping[str, Any], gid: str) -> bool:
    """True for a record about ANOTHER server's permissions (``failed_in``, 2026-12-29:
    a call made there on this server's behalf), which this server's grant cannot fix."""
    origin = str(record.get("failed_in") or "").strip()
    return bool(origin) and origin != gid


def _custom_targets(manifest: Optional[Manifest], key: str) -> bool:
    """True when ``key``'s targets are the bot's own things, not roles or channels
    (``Feature.target_kind`` "custom", 2026-12-29)."""
    try:
        return manifest is not None and bool(manifest.has_custom_targets(key))
    except Exception:
        return False


#: The longest name a bot-supplied target name is sent with.
_MAX_TARGET_NAME = 100


async def _custom_target_names(reader: Optional[Callable[[str, List[str]], Awaitable[Any]]],
                               gid: str, targets: Iterable[str]) -> Dict[str, str]:
    """``reader``'s names of the bot's own targets, plain text on one line, at most
    ``_MAX_TARGET_NAME`` characters. Empty with no targets, without a reader or when it
    fails (logged by type)."""
    wanted = list(dict.fromkeys(targets))
    if reader is None or not wanted:
        return {}
    try:
        found = dict(await reader(gid, wanted) or {})
        named = {str(k).strip(): " ".join(v.split()) for k, v in found.items() if isinstance(v, str)}
    except Exception as exc:
        logger.warning("Target names unreadable (%s) guild=%s", type(exc).__name__, gid)
        return {}
    return {t: n if len(n) <= _MAX_TARGET_NAME else n[:_MAX_TARGET_NAME - 3] + "..."
            for t, n in named.items() if n}


def make_permission_router(*, guild_admin: Callable[..., Any],
                           incidents_collection: Callable[[], Any],
                           manifest_getter: Callable[[], Manifest],
                           record_grant_urls: bool = False,
                           present_targets: Optional[Callable[[str, str], Awaitable[Any]]] = None,
                           target_names: Optional[Callable[[str, List[str]], Awaitable[Any]]] = None,
                           ) -> APIRouter:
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
    route still only reads: a gone target's record stays until the panel closes it.

    ``record_grant_urls=True`` (2026-12-21, opt-in; False answers exactly as before) also
    gives every record its own ``grant_url``: the bot's role plus only the names THAT
    record still lacks server-wide (None when it lacks none, or when the role or the
    client id cannot be had), so a page showing some of the records (a settings section)
    offers no grant that only another record needs.

    ``present_targets`` (2026-12-21, B12, opt-in; None answers exactly as before): an async
    ``(guild_id, feature_key) -> ids or None`` naming the targets the bot's content still
    has (the role buttons of the stored guide or board). A target's record whose target is
    not among them is LEFT OUT of the answer (never deleted: the route only reads), asked
    once per feature per request and only when such a record is there. None, or a reader
    that fails (logged by type), leaves every record in.

    A record of a feature whose targets are the bot's own things (``Feature.target_kind``
    "custom", 2026-12-29) also carries ``target_kind`` "custom", and its ``target_name``
    comes from ``target_names``: an async ``(guild_id, targets) -> {target: name}``, asked
    once per request with every such target and only when there is one. The name is sent as
    plain text (the page draws it as text, never as markdown or HTML); None for a target it
    does not name, without the reader, or when it fails (logged by type). Such a target is
    never looked up among the server's roles.

    A record about another server's permissions (``failed_in``, 2026-12-29) is never
    ``fixable_by_grant`` and adds nothing to any ``grant_url``: this server's grant would
    not fix it. Its text names the server it is about."""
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
        # The bot's own targets (2026-12-29) are no roles: the bot names them.
        aims = [(str(r.get("feature") or ""), _record_target(r))
                for r in records if isinstance(r, Mapping)]
        own = [aim for key, aim in aims if aim is not None and _custom_targets(manifest, key)]
        own_names = await _custom_target_names(target_names, gid, own)
        targeted = any(aim is not None and not _custom_targets(manifest, key) for key, aim in aims)
        facts = await dashboard_facts(gid, need_roles=targeted, need_channels=False)
        client_id: Optional[str] = None
        if record_grant_urls and records and facts.self_role is not None:
            client_id = await _client_id()
        entries: List[Dict[str, Any]] = []
        lacking: List[str] = []
        present: Dict[str, Optional[set]] = {}
        for record in records:
            if not isinstance(record, Mapping):
                continue
            key = str(record.get("feature") or "")
            if not key:
                continue
            aimed = _record_target(record)
            if present_targets is not None and aimed is not None:
                if key not in present:
                    try:
                        ids = await present_targets(gid, key)
                        present[key] = None if ids is None else {str(i) for i in ids}
                    except Exception as exc:
                        logger.warning("Present targets unreadable (%s) guild=%s feature=%s",
                                       type(exc).__name__, gid, key)
                        present[key] = None
                if present[key] is not None and aimed not in present[key]:
                    continue
            missing = _names(record.get("missing"))
            still = [] if _failed_elsewhere(record, gid) else _lacking_now(facts.server, missing)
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
            if record_grant_urls:
                # This record's own link (2026-12-21): only what IT still lacks.
                entry["grant_url"] = (grant_url(client_id, gid, facts.self_role, still)
                                      if still and client_id else None)
            target = _record_target(record)
            if target is not None and _custom_targets(manifest, key):
                entry["target"] = target
                entry["target_name"] = own_names.get(target)
                entry["target_kind"] = "custom"
            elif target is not None:
                role = facts.roles.get(target) if facts.roles_known else None
                entry["target"] = target
                entry["target_name"] = role.name if role is not None else None
            entries.append(entry)
        entries.sort(key=lambda e: e["last_seen"] or 0, reverse=True)

        link = None
        if lacking and facts.self_role is not None:
            if client_id is None:
                client_id = await _client_id()
            link = grant_url(client_id, gid, facts.self_role, lacking)
        return {"incidents": entries, "grant_url": link}

    return router


# -- Warnings (round D2a, 2026-12-22: TheCodex's and TheHost's copies moved here) ----------


async def warnings_detail(guild_id: Any, *verdicts: Verdict) -> Optional[Dict[str, Any]]:
    """The warnings of a save that went through, as the engine's detail (each text once,
    with a Grant permissions link for what a grant fixes), or None when there are none.
    ``verdicts`` are what the save's checks returned (``enforce_settings``), merged. The
    panel shows the same warnings after a save ("Saved With a Warning")."""
    warnings = Verdict.merge(*verdicts).warnings
    if not warnings:
        return None
    return await detail_for(Verdict(warnings=warnings), guild_id)


def add_permission_warnings_route(router: APIRouter, *,
                                  manifest_getter: Callable[[], Manifest],
                                  values_for: Callable[[str], Awaitable[Mapping[str, Any]]],
                                  current_user: Callable[..., Any],
                                  read_gate: Callable[[dict, str], Awaitable[Any]],
                                  parse_guild_id: Callable[[str], Any] = lambda g: str(int(g)),
                                  ) -> Callable[..., Awaitable[dict]]:
    """Register ``GET /guilds/{guild_id}/permission-warnings?features=`` on the bot's own
    ``router`` (a plain route there, in the place the call is made, so the app's route list
    and its order are what a hand-written route gave) and return its endpoint, which the
    bot keeps under the name ``get_permission_warnings``.

    The route answers what the bot will do less
    well in the features named (comma-separated manifest keys) that are ON, as the panel's
    warnings block shows them while a feature is on (an unpingable ping role, an optional
    permission missing). Answers ``{"warnings": detail | None}``: the engine's detail with
    warnings only, each text once, and a Grant permissions link for what a grant fixes. A
    key the manifest does not hold is ignored; nothing named (or nothing on) answers None
    without reading the settings or Discord.

    For a manifest declaring ``saved_never_blocks`` the answer carries the PROBLEMS of those
    features too (2026-12-27): nothing refused them when the feature went on, so this is
    where the page says them, as the panel's page does (``switched_on_option_notes``,
    ``switch_page_note``). A check that could not run (scope "unknown") is left out. Any
    other manifest answers warnings only, as before.

    - ``current_user``: the bot's session dependency (401 otherwise).
    - ``read_gate(session, guild_id)``: the bot's READ gate (cached panel access), awaited
      first, raising its own 403.
    - ``parse_guild_id``: the path id as the bot reads it (its own 400 for a bad id).
    - ``values_for(guild_id)``: the server's settings resolved as the bot resolves them
      (``permission_save.permission_values`` over what is stored).
    - ``manifest_getter()``: the bot's ``MANIFEST``.

    The Discord read is sized to what the features' chains need (``dashboard_facts``)."""

    @router.get("/guilds/{guild_id}/permission-warnings")
    async def get_permission_warnings(
        guild_id: str,
        features: str = "",
        session: dict = Depends(current_user),
    ) -> dict:
        await read_gate(session, guild_id)
        gid = str(parse_guild_id(guild_id))
        manifest = manifest_getter()
        keys = [k for k in dict.fromkeys(f.strip() for f in features.split(","))
                if k in manifest.features]
        if not keys:
            return {"warnings": None}
        values = await values_for(gid)
        on = [k for k in keys if manifest.feature(k).is_on(values)]
        if not on:
            return {"warnings": None}
        chain = [item for key in on for item in manifest.chain(key)]
        facts = await dashboard_facts(
            gid,
            need_roles=any(item.roles for item in chain),
            need_channels=any(item.channels for item in chain),
        )
        verdicts = [await check_feature(manifest, key, values, gid, facts=facts) for key in on]
        found = Verdict.merge(*verdicts)
        problems = ()
        if manifest.saved_never_blocks:
            problems = tuple(p for p in found.problems if p.scope != "unknown")
        if not problems and not found.warnings:
            return {"warnings": None}
        return {"warnings": await detail_for(
            Verdict(problems=problems, warnings=found.warnings), gid, facts=facts,
            message=SWITCHED_ON_MESSAGE if problems else None)}

    return get_permission_warnings


# -- Readiness before the press (round E1, 2026-12-22, owner ruling) ------------------------


def readiness_answer(manifest: Manifest, values: Mapping[str, Any], facts: StaticFacts, *,
                     guild_id: Any, client_id: Any) -> Dict[str, Any]:
    """The readiness of every switch path of ``manifest`` (``switch_paths``), as
    ``add_switch_readiness_route`` answers it: ``{"switches": {path: entry}}``, each entry
    ``{"ready": bool, "problems": [...], "grant_url": str | None}``. ``ready`` is the
    core's ``evaluate_switch_ready`` passing (permission needs only; a ``Required``
    setting stays the save's refusal); ``problems`` are its problems in the panel's words
    (``text``, ``missing``, ``fixable_by_grant``, ``setting``); ``grant_url`` is Discord's
    authorize page for what a grant fixes, None when nothing is or the bot's role cannot be
    read (``permission_problem_detail``). Pure: the reads are the caller's.

    Round E3 (2026-12-22) adds to every entry:

    - ``checked``: False when the check could not run (every problem of scope "unknown",
      such as a role list Discord did not answer). Such an entry is ``ready: True`` (a
      page never greys a switch out because the check could not run; the save's own
      check stays the backstop and still fails closed) and carries the problems so the
      page can say it could not check. True otherwise.
    - ``causes``: the SAVED settings that keep the switch from being ready (the core's
      ``switch_ready_causes``), each ``{setting, label, action, text}`` with ``action``
      "switch_off" or "clear" and ``text`` the plain sentence, so the page names the
      setting and offers its way out (a lock never refuses one). Empty when ready."""
    switches: Dict[str, Any] = {}
    for path in switch_paths(manifest):
        verdict = evaluate_switch_ready(manifest, path, values, facts)
        if verdict.ok:
            switches[path] = {"ready": True, "checked": True, "problems": [], "grant_url": None,
                              "causes": []}
            continue
        detail = permission_problem_detail(
            Verdict(problems=verdict.problems), guild_id=str(guild_id), client_id=client_id,
            self_role_perms=facts.self_role,
        )
        if all(p.scope == "unknown" for p in verdict.problems):
            switches[path] = {"ready": True, "checked": False, "problems": detail["problems"],
                              "grant_url": None, "causes": []}
            continue
        causes = [{"setting": c.setting, "label": c.label, "action": c.action,
                   "text": c.text(bold=False)}
                  for c in switch_ready_causes(manifest, path, values, facts)]
        switches[path] = {"ready": False, "checked": True, "problems": detail["problems"],
                          "grant_url": detail["grant_url"], "causes": causes}
    return {"switches": switches}


def add_switch_readiness_route(router: APIRouter, *,
                               manifest_getter: Callable[[], Manifest],
                               values_for: Callable[[str], Awaitable[Mapping[str, Any]]],
                               current_user: Callable[..., Any],
                               read_gate: Callable[[dict, str], Awaitable[Any]],
                               parse_guild_id: Callable[[str], Any] = lambda g: str(int(g)),
                               ) -> Callable[..., Awaitable[dict]]:
    """Register ``GET /guilds/{guild_id}/switch-readiness`` on the bot's own ``router``
    (round E1, 2026-12-22, opt-in; the shape and placement of
    ``add_permission_warnings_route``) and return its endpoint, which the bot keeps under
    the name ``get_switch_readiness``.

    The route answers, before anyone presses a switch, whether the bot could honour each
    switch of the manifest NOW (``readiness_answer``): judged "as if switched on" against
    the stored settings, server-wide needs always, a channel or role need only when its
    setting holds a value, a sub-switch on its own needs while its master switch is off. A
    page greys out a switch that is off and not ready, with the problems and the Grant
    permissions link beside it; a switch that is on is never greyed out. The settings
    save keeps its own refusal as the server-side backstop.

    - ``current_user``: the bot's session dependency (401 otherwise).
    - ``read_gate(session, guild_id)``: the bot's READ gate (cached panel access), awaited
      first, raising its own 403.
    - ``parse_guild_id``: the path id as the bot reads it (its own 400 for a bad id).
    - ``values_for(guild_id)``: the server's settings resolved as the bot resolves them
      (``permission_save.permission_values`` over what is stored).
    - ``manifest_getter()``: the bot's ``MANIFEST``.

    Failures (``dashboard_facts``, which never raises for Discord): server permissions or
    a channel that cannot be read fail OPEN (the switch shows ready, and the save's own
    check still runs); a role list that cannot be read is answered ``checked: False``
    (round E3, 2026-12-22: until then it failed closed and greyed the switch out with
    nothing that re-read it), the switch not greyed out and its "could not check" words
    given, while the save still refuses a role it cannot check. Nothing internal is
    answered: texts, permission names, setting paths and Discord's authorize link only.
    One Discord read for the whole answer, sized to what the manifest needs."""

    @router.get("/guilds/{guild_id}/switch-readiness")
    async def get_switch_readiness(
        guild_id: str,
        session: dict = Depends(current_user),
    ) -> dict:
        await read_gate(session, guild_id)
        gid = str(parse_guild_id(guild_id))
        manifest = manifest_getter()
        manifest.ensure_valid()
        if not switch_paths(manifest):
            return {"switches": {}}
        values = await values_for(gid)
        features = list(manifest.features.values())
        facts = await dashboard_facts(
            gid,
            need_roles=any(item.roles for item in features),
            need_channels=any(item.channels for item in features),
        )
        return readiness_answer(manifest, values, facts, guild_id=gid, client_id=await _client_id())

    return get_switch_readiness


__all__ = [
    "ACCESS_ROLE_MESSAGE",
    "ENABLE_MESSAGE",
    "GRANT_LINK_SENTENCE",
    "LOCKED_MESSAGE",
    "INCIDENTS_READ_LIMIT",
    "PROBLEM_MESSAGE",
    "SettingCheck",
    "SwitchCheck",
    "WARNING_MESSAGE",
    "add_permission_warnings_route",
    "add_switch_readiness_route",
    "check_action_roles",
    "check_feature",
    "check_settings",
    "clear_incidents_after_save",
    "dashboard_facts",
    "detail_for",
    "enforce_action_roles",
    "enforce_feature",
    "enforce_setting",
    "enforce_settings",
    "incidents_cleared_by_save",
    "make_permission_router",
    "nothing_to_check",
    "own_problem",
    "permission_problem_detail",
    "raise_for_verdict",
    "readiness_answer",
    "refusal_message",
    "required_clear_patch",
    "stored_values",
    "switch_checks",
    "switch_paths",
    "warnings_detail",
]
