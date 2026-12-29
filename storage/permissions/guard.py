# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""The runtime guard with the bot's own manifest and incident store filled in (2026-12-21).

Promoted from TheHost's ``Features/permission_guard.py`` (owner ruling 2026-12-21), so every
bot that puts its elevated Discord calls under the guard uses one helper. It imports
discord.py through ``discord_facts``, so ``permissions/__init__.py`` does NOT import it (a
dashboard imports the package without discord.py); a bot imports it directly::

    from storage.permissions.guard import GuardRefused, clear_incident, guarded, note_refusal

It finds the bot's two seam pieces lazily, on every call, so importing it costs nothing and
a bot that has not opted in is unaffected:

- the manifest: ``storage/settings/permissions.py`` ``MANIFEST`` (template
  ``Settings/storage/permissions_reference.py``);
- the incident store: ``storage/settings/incidents.py`` ``get_incidents()``, the ONE
  process-wide ``PermissionIncidents`` the admin panel's ``PERMISSION_INCIDENTS`` binding
  also returns (the store remembers what it already closed only while every reader and
  writer shares one instance). It may raise while the database is not up yet.

What each call does:

- ``guarded``: ``run_guarded`` with both filled in. The pre-check reads only the discord.py
  cache, so it costs no request; a pre-check problem records the incident and the call is
  NOT made; Discord's ``Forbidden`` is recorded and swallowed (``result.forbidden``); any
  other exception propagates unchanged, so every call site keeps its own error handling;
  success clears the feature's incident unless ``clear_on_success=False`` (one action on
  several targets: then ``clear_incident`` once, after every target worked).
- ``note_refusal``: records an incident for a call the bot's OWN check refused before the
  guard ran (a moderator-role rule, a feature's own role check), so the admin sees that
  refusal too. It never makes a Discord call and never raises.
- ``GuardRefused``: for a call site whose failure path is an exception.
- ``clear_incidents`` / ``clear_setting_incidents`` / ``clear_switched_off_incidents``
  (2026-12-21): close incidents after a settings save, through the same per-key write
  ordering, for a changed role or channel setting and a switch saved off; the features
  come from the manifest (``Manifest.incidents_cleared_by_setting`` /
  ``incidents_cleared_by_switch``).
  The admin engine calls them after its own saves, a bespoke flow through
  ``admin.flow.PanelFlow``. Never raise.
- Targets (2026-12-21): a ``per_target`` feature keeps one incident per target, the role
  a call acts on (``guarded`` / ``note_refusal`` / ``clear_incident`` take ``target=``,
  default the ``role``); a success closes only its own target's, and ``clear_incidents``
  closes every target of such a feature. Every other feature is keyed as before. A
  feature declaring ``target_kind="custom"`` (2026-12-29) has targets of the bot's own (a
  forwarding rule's id), always named with ``target=``.
- Another server's record (2026-12-29): ``record_guild=`` on ``guarded``, ``note_refusal``
  and ``clear_incident`` (a guild object or an id; default ``guild``, as before) keeps the
  incident under the server that OWNS the work while ``guild``, where the call is made, is
  the one checked. For a message forwarded to another server's channel: that server's
  permissions decide, and only the rule's own server is shown the failure. Pass it on
  every call of such a feature, same-server ones too (``PermissionIncidents.record``
  ``failed_in``). ``guild`` must be a server the bot is in; one it has left has no
  permissions to judge.

Without the incident store (no ``incidents.py``, or the database not up yet) the guard still
checks and still calls; it only records nothing. Without a manifest (a bot that has not
opted in) the call simply runs: nothing is checked or recorded, and a ``Forbidden`` comes
back as ``GuardResult(ok=False, forbidden=True)``, so a call site written for the guard
reads it exactly as a refusal.

Incident writes in the background (``defer_incidents=True`` on ``guarded``,
``note_refusal`` and ``clear_incident``, 2026-12-21, owner ruling; default off). A record
or clear is a database write, and a call site holding a lock its game cannot wait behind
(a counting channel's) must never wait for the database. With the option, the Discord
call is still made where it is, in order, and only the store's ``record`` / ``clear`` is
handed to a background task, held by strong reference until done, its failure logged by
type only. Writes stay in order PER server and feature, whatever mode each was made in: a
deferred write waits for the writes before it on the same key, and a direct write waits
for any deferred one still pending there, so a clear never overtakes its record.
``drain_incidents`` waits for the pending ones (tests, and a bot's shutdown before its
database closes).
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any, Awaitable, Callable, Dict, Iterable, Mapping, Optional, Set, Tuple

import discord

from ..log import get_logger
from .discord_facts import (
    GuardResult,
    GuildFacts,
    _with_target,
    incident_server_scope,
    incident_target,
    incident_text,
    record_server,
    removal_keyword,
    run_guarded,
)
from .evaluate import evaluate, evaluate_action
from .manifest import ids_changed

logger = get_logger("PermissionGuard")

# The bot's seam modules, beside this package (``storage.settings.*`` in a bot). Named
# here so the engine's own tests can point them at a stand-in.
_ROOT_PACKAGE = __name__.rsplit(".", 2)[0]
_MANIFEST_MODULE = f"{_ROOT_PACKAGE}.settings.permissions"
_INCIDENTS_MODULE = f"{_ROOT_PACKAGE}.settings.incidents"


class GuardRefused(Exception):
    """Raised by a call site whose failure path is an exception: the guarded call was
    skipped for a missing permission or refused by Discord, and the incident is already
    recorded. ``result`` is the guard's ``GuardResult``."""

    def __init__(self, result: GuardResult):
        self.result = result
        super().__init__(
            "Discord refused the call" if result.forbidden
            else "A permission the call needs is missing"
        )


def _optional_module(name: str) -> Any:
    """The module ``name``, or None when it (or a package above it) does not exist. Any
    other import failure is logged with its traceback and read as absent, so a broken seam
    never stops the call it guards."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        absent = exc.name or ""
        if absent and (name == absent or name.startswith(absent + ".")):
            return None
        logger.exception(f"Could not import {name}")
        return None
    except Exception:
        logger.exception(f"Could not import {name}")
        return None


def _manifest() -> Any:
    """The bot's ``MANIFEST``, or None when the bot has none."""
    module = _optional_module(_MANIFEST_MODULE)
    return getattr(module, "MANIFEST", None) if module is not None else None


def _incidents() -> Any:
    """The bot's process-wide incident store, or None when it has none or it cannot be
    built yet."""
    module = _optional_module(_INCIDENTS_MODULE)
    getter = getattr(module, "get_incidents", None) if module is not None else None
    if getter is None:
        return None
    try:
        return getter()
    except Exception as e:
        logger.debug(f"Permission guard runs without the incident store: {e}")
        return None


# -- Ordered, optionally deferred, incident writes ---------------------------

#: Background incident writes still running, held by strong reference until done.
_pending: Set["asyncio.Future[Any]"] = set()
#: The last write (a background task, or a direct write's marker) on each
#: (server, feature) key, which the next write on that key waits for.
_tails: Dict[Tuple[str, str], "asyncio.Future[Any]"] = {}


def _write_key(guild_id: Any, feature_key: Any) -> Tuple[str, str]:
    return str(guild_id), str(feature_key)


async def _wait_for(previous: Optional["asyncio.Future[Any]"]) -> None:
    """Wait for the write before this one on the same key (never raises: its failure is
    its own; one from another event loop, a finished test's, is not waited for)."""
    if previous is None or previous.done():
        return
    try:
        if previous.get_loop() is not asyncio.get_running_loop():
            return
    except Exception:
        return
    await asyncio.wait({previous})


def _forget_tail(key: Tuple[str, str], fut: "asyncio.Future[Any]") -> None:
    if _tails.get(key) is fut:
        del _tails[key]


def _schedule(key: Tuple[str, str], write: Callable[[], Awaitable[Any]]) -> None:
    """Run ``write`` in the background, after every earlier write on ``key``."""
    previous = _tails.get(key)

    async def run() -> None:
        await _wait_for(previous)
        try:
            await write()
        except Exception as exc:
            logger.warning(f"Permission incident write failed in the background "
                           f"({type(exc).__name__}) guild={key[0]} feature={key[1]}")

    task = asyncio.get_running_loop().create_task(run())
    _pending.add(task)
    _tails[key] = task

    def done(t: "asyncio.Future[Any]") -> None:
        _pending.discard(t)
        _forget_tail(key, t)

    task.add_done_callback(done)


async def _direct(key: Tuple[str, str], write: Callable[[], Awaitable[Any]]) -> Any:
    """Make ``write`` now, after any earlier write still pending on ``key``; a write on
    ``key`` made meanwhile waits for this one. Its result and exceptions are the store's."""
    previous = _tails.get(key)
    marker: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
    _tails[key] = marker
    try:
        await _wait_for(previous)
        return await write()
    finally:
        if not marker.done():
            marker.set_result(None)
        _forget_tail(key, marker)


class _OrderedIncidents:
    """The bot's ``PermissionIncidents`` with every guard write ordered per key, and
    handed to the background when ``defer`` is True (``record`` / ``clear`` then return
    True at once)."""

    def __init__(self, store: Any, defer: bool):
        self._store = store
        self._defer = defer

    async def _write(self, guild_id: Any, feature: Any, write: Callable[[], Awaitable[Any]]) -> Any:
        key = _write_key(guild_id, feature)
        if self._defer:
            _schedule(key, write)
            return True
        return await _direct(key, write)

    async def record(self, guild_id: Any, feature: str, *args: Any, **kwargs: Any) -> Any:
        return await self._write(guild_id, feature,
                                 lambda: self._store.record(guild_id, feature, *args, **kwargs))

    async def clear(self, guild_id: Any, feature: str, **kwargs: Any) -> Any:
        return await self._write(guild_id, feature,
                                 lambda: self._store.clear(guild_id, feature, **kwargs))

    async def clear_every_target(self, guild_id: Any, feature: str) -> Any:
        """Every record of ``feature`` (2026-12-21, a ``per_target`` feature's), on the
        same per (server, feature) ordering, so it never overtakes a target's record still
        being written. A store without ``clear_every_target`` gets the plain clear."""
        every = getattr(self._store, "clear_every_target", None)
        if every is None:
            return await self.clear(guild_id, feature)
        return await self._write(guild_id, feature, lambda: every(guild_id, feature))


def _ordered(store: Any, defer: bool) -> Any:
    return _OrderedIncidents(store, defer) if store is not None else None


async def drain_incidents(timeout: Optional[float] = None) -> int:
    """Wait for every background incident write (``defer_incidents=True``) to finish, up
    to ``timeout`` seconds; what is still running then is cancelled. Returns how many were
    cancelled. For tests, and for a bot's shutdown before its database closes."""
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    while True:
        waiting = {t for t in _pending if not t.done() and t.get_loop() is loop}
        if not waiting:
            return 0
        left = None if deadline is None else deadline - loop.time()
        if left is not None and left <= 0:
            for task in waiting:
                task.cancel()
            await asyncio.wait(waiting)
            logger.warning(f"Permission incident writes cancelled at shutdown count={len(waiting)}")
            return len(waiting)
        await asyncio.wait(waiting, timeout=left)


async def guarded(guild: Any, feature_key: str, action: Callable[[], Awaitable[Any]], *,
                  channel: Any = None, role: Any = None, role_use: str = "assign",
                  where: str = "", channel_setting: Optional[str] = None,
                  clear_on_success: bool = True, defer_incidents: bool = False,
                  target: Any = None, record_incidents: bool = True,
                  record_guild: Any = None) -> GuardResult:
    """Run one elevated Discord call for ``feature_key`` under the permission guard.

    The arguments are ``run_guarded``'s (see its docstring), with the bot's manifest and
    incident store filled in. ``role_use="remove"`` checks a role the call takes away.
    ``where`` is a short note of the call site, never member data. Without a manifest the
    call runs unchecked (see the module docstring). ``defer_incidents=True`` makes the
    incident record or clear in the background (the module docstring), for a call made
    under a lock that must never wait for the database; the Discord call itself is made
    here as always. ``target`` (2026-12-21): for a ``per_target`` feature, the target its
    incident is kept under (default: the ``role``); ignored for any other feature.
    ``record_incidents=False`` (2026-12-21, B2; default True, as before): the call is
    checked and made as always, but nothing is recorded or cleared, for upkeep a
    switched-off feature still does (TheCodex's hourly whitelist role cleanup while the
    Whitelist System is off), so an off feature's page never shows a live notice.
    ``record_guild`` (2026-12-29; default ``guild``): the server the incident is recorded
    and cleared under, for a call made in ``guild`` on another server's behalf (the module
    docstring)."""
    manifest = _manifest()
    if manifest is None:
        try:
            result = await action()
        except discord.Forbidden:
            logger.info(f"Discord refused an unguarded call guild={getattr(guild, 'id', '?')} "
                        f"feature={feature_key} where={where or '-'} (no manifest)")
            return GuardResult(ok=False, forbidden=True)
        return GuardResult(ok=True, result=result)
    keyed = {} if target is None else {"target": target}
    if record_guild is not None:
        keyed["record_guild"] = record_guild
    store = _ordered(_incidents(), defer_incidents) if record_incidents else None
    return await run_guarded(
        store, manifest, guild, feature_key, action,
        channel=channel, role=role, role_use=role_use, where=where,
        channel_setting=channel_setting, clear_on_success=clear_on_success, **keyed,
    )


async def clear_incident(guild: Any, feature_key: str, *,
                         values: Optional[Mapping[str, Any]] = None,
                         defer_incidents: bool = False, target: Any = None,
                         record_guild: Any = None) -> None:
    """Close ``feature_key``'s incident in ``guild``: the one clear after a multi-target
    run in which every target worked. Nothing without the store.

    ``values`` (2026-12-21, owner ruling; default None, no check): the feature's stored
    settings. When given, the incident is closed only when the feature, judged over them
    (``evaluate``, the cache's facts, its switches as given), is clean, for a feature whose
    one incident covers several stored items (every house role): one item working says
    nothing about another. A verdict that cannot read the server is not clean. A failed
    check closes nothing (logged).

    ``target`` (2026-12-21): for a ``per_target`` feature, close only that target's
    record. Without it (or for any other feature) the feature's one record closes, as
    before.

    ``record_guild`` (2026-12-29; default ``guild``): the server the incident was recorded
    under. ``values`` are still judged against ``guild``."""
    incidents = _incidents()
    if incidents is None:
        return
    manifest = None
    if values is not None:
        try:
            manifest = _manifest()
            if manifest is None:
                return
            verdict = evaluate(manifest, feature_key, values, GuildFacts(guild))
        except Exception:
            logger.warning(f"Could not judge the {feature_key} incident in guild "
                           f"{getattr(guild, 'id', '?')}", exc_info=True)
            return
        if not verdict.ok:
            return
    keyed: dict = {}
    if target is not None:
        keyed = _with_target(incident_target(manifest if manifest is not None else _manifest(),
                                             feature_key, target))
    record_id, _origin = record_server(guild, record_guild)
    await _ordered(incidents, defer_incidents).clear(record_id, feature_key, **keyed)


async def clear_incidents(guild: Any, feature_keys: Iterable[str], *, store: Any = None,
                          defer_incidents: bool = False, manifest: Any = None) -> list:
    """Close each of ``feature_keys``' incidents in ``guild`` (an object with ``id``, or
    the id), in order, through the guard's per (server, feature) write ordering, so a
    clear never overtakes a record still being written in the background. ``store`` is
    the incident store to clear (the admin panel passes its ``PERMISSION_INCIDENTS``),
    else the bot's seam store; nothing without either. Returns the keys handed to the
    store. Never raises: a failed clear is logged by type and the next key is tried
    (2026-12-21).

    A ``per_target`` feature (2026-12-21) closes EVERY record it has, each target's
    and its one record (``clear_every_target``): a feature switched off or a setting
    change closes all of them. ``manifest`` defaults to the bot's seam manifest."""
    incidents = store if store is not None else _incidents()
    if incidents is None:
        return []
    guild_id = getattr(guild, "id", guild)
    keys = list(dict.fromkeys(feature_keys or ()))
    every: set = set()
    if keys:
        try:
            manifest = manifest if manifest is not None else _manifest()
            if manifest is not None:
                every = {key for key in keys if manifest.is_per_target(key)}
        except Exception:
            logger.warning("Could not read which features keep incidents per target", exc_info=True)
            every = set()
    done: list = []
    for key in keys:
        try:
            ordered = _ordered(incidents, defer_incidents)
            if key in every:
                await ordered.clear_every_target(guild_id, key)
            else:
                await ordered.clear(guild_id, key)
        except Exception as exc:
            logger.warning(f"Permission incident not cleared ({type(exc).__name__}) "
                           f"guild={guild_id} feature={key}")
            continue
        done.append(key)
    return done


async def clear_setting_incidents(guild: Any, setting: str, before: Any, after: Any, *,
                                  manifest: Any = None, store: Any = None,
                                  defer_incidents: bool = False) -> list:
    """A CHANGED role or channel setting closes its features' incidents (2026-12-21,
    owner rulings; promoted from TheHost's ``_forget_role_incident`` and TheCodex's
    ``role_incidents.py``, and widened to channels by ruling R2): the role or channel
    that failed is no longer configured, so nothing would ever act on it again, and the
    bot's next call judges the new one.

    Call only after the save went through. ``before`` / ``after`` are the stored and the
    saved value (one id, a list, None); compared as sets of ids (``ids_changed``), so a
    reorder or the same id as text and as a number clears nothing. The features are
    ``manifest.incidents_cleared_by_setting(setting)``: those whose ``RoleNeed`` or
    ``ChannelNeed`` reads it, plus those naming it in ``cleared_by``. ``manifest``
    defaults to the bot's seam manifest, ``store`` to its seam store. Returns the keys
    cleared; never raises."""
    try:
        manifest = manifest if manifest is not None else _manifest()
        if manifest is None or not ids_changed(before, after, manifest.ids_mode(setting)):
            return []
        keys = manifest.incidents_cleared_by_setting(setting)
    except Exception:
        logger.warning(f"Could not read the features of setting {setting}", exc_info=True)
        return []
    return await clear_incidents(guild, keys, store=store, defer_incidents=defer_incidents,
                                 manifest=manifest)


async def clear_switched_off_incidents(guild: Any, path: str, value: Any, *,
                                       manifest: Any = None, store: Any = None,
                                       defer_incidents: bool = False) -> list:
    """A switch saved OFF closes the incidents of every feature it switches off
    (2026-12-21, owner ruling, promoted from TheCodex's ``switch_incidents.py``): an off
    feature does not run, so nothing else would close them. The features are
    ``manifest.incidents_cleared_by_switch(path, value)``: every feature with a ``when``
    switch at ``path`` that ``value`` leaves off, except those that
    ``keep_incident_when_off`` (TheHost's Counting Channel Lock and counting roles).
    Nothing when ``value`` turns the switch on. Call only after the save went through.
    Returns the keys cleared; never raises."""
    try:
        manifest = manifest if manifest is not None else _manifest()
        if manifest is None:
            return []
        keys = manifest.incidents_cleared_by_switch(path, value)
    except Exception:
        logger.warning(f"Could not read the features of switch {path}", exc_info=True)
        return []
    return await clear_incidents(guild, keys, store=store, defer_incidents=defer_incidents,
                                 manifest=manifest)


async def note_refusal(guild: Any, feature_key: str, *, role: Any = None, channel: Any = None,
                       role_use: str = "assign", where: str = "",
                       channel_setting: Optional[str] = None,
                       defer_incidents: bool = False, target: Any = None,
                       record_guild: Any = None) -> bool:
    """Record an incident for a call the bot's own check refused before the guard.

    Asks the manifest the guard's own question (``evaluate_action``) and records what it
    finds, with the same rules as the guard: nothing is recorded when the verdict is fine
    or when its only problems are "could not read". Returns True when an incident was
    handed to the store. Never raises: a refusal is already the outcome, and the caller
    must not fail over this note. Without a manifest or a store it records nothing.
    ``defer_incidents=True`` makes the record in the background (the module docstring).
    ``target`` (2026-12-21): for a ``per_target`` feature, the target the record is kept
    under (default: the ``role``), so a refusal of one role is never closed by another
    role working; ignored for any other feature. ``record_guild`` (2026-12-29; default
    ``guild``): the server the record is kept under, as for ``guarded``."""
    try:
        manifest = _manifest()
        if manifest is None:
            return False
        verdict = evaluate_action(
            manifest, feature_key, GuildFacts(guild),
            channel_id=getattr(channel, "id", channel), channel_setting=channel_setting,
            role_id=getattr(role, "id", role), role_use=role_use,
        )
        if verdict.ok or all(p.scope == "unknown" for p in verdict.problems):
            return False
        incidents = _incidents()
        if incidents is None:
            return False
        record_id, origin = record_server(guild, record_guild)
        await _ordered(incidents, defer_incidents).record(
            record_id, feature_key, tuple(verdict.missing()), where,
            text=incident_text(verdict.text(), guild, record_id, channel),
            server_scope=incident_server_scope(verdict),
            **_with_target(incident_target(manifest, feature_key, target,
                                           getattr(role, "id", role))),
            **removal_keyword(role_use, role), **origin,
        )
        return True
    except Exception:
        logger.warning(
            f"Could not note a refused {feature_key} call in guild {getattr(guild, 'id', '?')}",
            exc_info=True,
        )
        return False
