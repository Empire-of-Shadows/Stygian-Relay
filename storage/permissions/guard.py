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
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Set, Tuple

import discord

from ..log import get_logger
from .discord_facts import GuardResult, GuildFacts, incident_server_scope, run_guarded
from .evaluate import evaluate, evaluate_action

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

    async def clear(self, guild_id: Any, feature: str) -> Any:
        return await self._write(guild_id, feature, lambda: self._store.clear(guild_id, feature))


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
                  clear_on_success: bool = True, defer_incidents: bool = False) -> GuardResult:
    """Run one elevated Discord call for ``feature_key`` under the permission guard.

    The arguments are ``run_guarded``'s (see its docstring), with the bot's manifest and
    incident store filled in. ``role_use="remove"`` checks a role the call takes away.
    ``where`` is a short note of the call site, never member data. Without a manifest the
    call runs unchecked (see the module docstring). ``defer_incidents=True`` makes the
    incident record or clear in the background (the module docstring), for a call made
    under a lock that must never wait for the database; the Discord call itself is made
    here as always."""
    manifest = _manifest()
    if manifest is None:
        try:
            result = await action()
        except discord.Forbidden:
            logger.info(f"Discord refused an unguarded call guild={getattr(guild, 'id', '?')} "
                        f"feature={feature_key} where={where or '-'} (no manifest)")
            return GuardResult(ok=False, forbidden=True)
        return GuardResult(ok=True, result=result)
    return await run_guarded(
        _ordered(_incidents(), defer_incidents), manifest, guild, feature_key, action,
        channel=channel, role=role, role_use=role_use, where=where,
        channel_setting=channel_setting, clear_on_success=clear_on_success,
    )


async def clear_incident(guild: Any, feature_key: str, *,
                         values: Optional[Mapping[str, Any]] = None,
                         defer_incidents: bool = False) -> None:
    """Close ``feature_key``'s incident in ``guild``: the one clear after a multi-target
    run in which every target worked. Nothing without the store.

    ``values`` (2026-12-21, owner ruling; default None, no check): the feature's stored
    settings. When given, the incident is closed only when the feature, judged over them
    (``evaluate``, the cache's facts, its switches as given), is clean, for a feature whose
    one incident covers several stored items (every house role): one item working says
    nothing about another. A verdict that cannot read the server is not clean. A failed
    check closes nothing (logged)."""
    incidents = _incidents()
    if incidents is None:
        return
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
    await _ordered(incidents, defer_incidents).clear(guild.id, feature_key)


async def note_refusal(guild: Any, feature_key: str, *, role: Any = None, channel: Any = None,
                       role_use: str = "assign", where: str = "",
                       channel_setting: Optional[str] = None,
                       defer_incidents: bool = False) -> bool:
    """Record an incident for a call the bot's own check refused before the guard.

    Asks the manifest the guard's own question (``evaluate_action``) and records what it
    finds, with the same rules as the guard: nothing is recorded when the verdict is fine
    or when its only problems are "could not read". Returns True when an incident was
    handed to the store. Never raises: a refusal is already the outcome, and the caller
    must not fail over this note. Without a manifest or a store it records nothing.
    ``defer_incidents=True`` makes the record in the background (the module docstring)."""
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
        await _ordered(incidents, defer_incidents).record(
            guild.id, feature_key, tuple(verdict.missing()), where,
            text=verdict.text(), server_scope=incident_server_scope(verdict),
        )
        return True
    except Exception:
        logger.warning(
            f"Could not note a refused {feature_key} call in guild {getattr(guild, 'id', '?')}",
            exc_info=True,
        )
        return False
