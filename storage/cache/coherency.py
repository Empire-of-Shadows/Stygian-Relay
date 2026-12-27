# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""ChangeStreamWatcher - keep the cache coherent with MongoDB in real time.

The local cache is hit FIRST on reads. That is safe against this process's own writes
(they call ``cache.invalidate``), but another writer - a second bot instance, the web
hub, a manual DB edit - would otherwise leave us serving stale data until the TTL lapses.
MongoDB change streams close that gap: we subscribe to ``collection.watch()`` and drop
the affected collection's cache entries the instant a change lands, from the
authoritative source (the database itself).

Generalizes EcomRebuild's per-config watcher (``storage/config_manager.py`` ``_watch_loop``)
to any set of collections.

IMPORTANT - replica-set requirement: change streams only exist on a replica set (or
sharded cluster). A standalone ``mongod`` raises on ``watch()``, and so does a user without
the ``changeStream`` privilege. Whatever the cause (no replica set, no privilege, a stream
that dies, a resume token the server no longer has), a watcher never crashes the bot and
never spins: it keeps retrying in the background with a capped exponential backoff
(``RETRY_INITIAL_SECONDS`` doubling up to ``RETRY_MAX_SECONDS``). A stream that stayed open
for ``HEALTHY_STREAM_SECONDS`` before it failed has worked, so its backoff starts over; one
that opens and fails at once keeps backing off. While a stream is down the cache relies on
TTL expiry alone, which is exactly how a bot with no watched collections runs: still correct,
just not instant. When a stream comes back, its collection's cache is dropped once (a
"resync"), because changes made while it was down may never be delivered. So whether
coherency is live is a deployment property, not a code change.

What gets logged loud:

- change streams that never opened at all (a standalone ``mongod``, a missing privilege):
  ONE warning for the life of the process, however many watchers it runs, then INFO;
- a stream that HAD been live and is still down after ``OUTAGE_WARNING_SECONDS``: one
  warning for that outage, every outage, so a real later outage is never hidden; a blip
  that recovers sooner stays at INFO;
- a stream the server ends because its collection was dropped or renamed ("invalidate") is
  no outage at all: it is reopened and resynced quietly at INFO, ``on_degraded`` is not
  called and no warning is spent.

A resume token is only reused while it can work. A token the server no longer has, an
event that can never be delivered (one over 16 MB, an undecodable document) and a token
that failed ``MAX_ATTEMPTS_PER_TOKEN`` times in a row are all dropped: the next stream
starts fresh and the resync covers what was missed. The token kept is the stream's latest
one, which also moves while the stream is idle or the server filters events out, so a
quiet stream does not fall behind the oplog.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from bson.errors import BSONError
from pymongo.errors import OperationFailure, PyMongoError

from ..cache.backend import CacheBackend
from ..error_text import describe_error, traceback_for
from ..logging_compat import get_logger

logger = get_logger("ChangeStreamWatcher")

#: First wait after a failed or ended stream; doubles on every failure in a row.
RETRY_INITIAL_SECONDS = 1.0
#: Longest wait between two attempts (a standalone mongod is retried every 5 minutes).
RETRY_MAX_SECONDS = 300.0

#: A stream that stayed open at least this long before it failed or ended has worked: the
#: backoff starts over at ``RETRY_INITIAL_SECONDS`` and its resume token's failure count is
#: cleared. A stream that opens and fails sooner keeps backing off, so open-then-fail can
#: never become a tight loop.
HEALTHY_STREAM_SECONDS = 60.0

#: A stream that had been live and has been down at least this long is a real outage, worth
#: one WARNING (once per outage). Shorter blips (a primary stepdown) are logged at INFO.
OUTAGE_WARNING_SECONDS = 60.0

#: Server error codes after which the saved resume token can never be used again, so the
#: next attempt opens a fresh stream (the resync covers what was missed):
#: 260 InvalidResumeToken, 280 ChangeStreamFatalError, 286 ChangeStreamHistoryLost.
RESUME_TOKEN_LOST_CODES = frozenset({260, 280, 286})

#: Server error codes for a change event that can never be delivered, so resuming from the
#: same token would hit it again forever; handled like a lost token:
#: 10334 BSONObjectTooLarge (the event is over the 16 MB document limit).
UNDELIVERABLE_EVENT_CODES = frozenset({10334})

#: Failed attempts in a row from one resume token, with nothing gained in between, after
#: which the token is given up whatever the error was, so no error that recurs on a token
#: can keep a collection from ever getting a stream again.
MAX_ATTEMPTS_PER_TOKEN = 3

#: ``operationType`` of the synthetic change handed to ``on_change`` when a stream comes
#: back after being down: anything cached from the collection may be stale, drop it all.
RESYNC = "resync"

#: Whether this process has logged its one WARNING about change streams being unavailable
#: from the start (never live). Process-wide on purpose: a bot can run several watchers (the
#: engine's and its own), and they all fail for the same deployment reason, so later ones
#: log at INFO. Outages of a stream that had been live are warned per outage instead.
_warning_logged = False

#: The clock that times healthy streams and outages (patched by tests).
_monotonic = time.monotonic


def ignored_update_filter(fields: Iterable[str]) -> List[dict]:
    """The ``watch()`` pipeline that keeps updates touching only ``fields`` on the server.

    Such an update never reaches the bot: no event on the wire, no ``updateLookup`` fetch.
    Mirrors ``ChangeStreamWatcher._only_ignored_fields`` (which stays as a second line):
    every event that is not an update passes (insert, replace, delete, invalidate, drop),
    so does an update with ``truncatedArrays`` or with no field paths at all, and so does
    an update with at least one updated or removed path that is neither an ignored field
    nor a dotted path under one."""
    paths = {"$concatArrays": [
        {"$map": {
            "input": {"$objectToArray": {"$ifNull": ["$updateDescription.updatedFields", {}]}},
            "as": "kv",
            "in": "$$kv.k",
        }},
        {"$ifNull": ["$updateDescription.removedFields", []]},
    ]}
    under_ignored = {"$or": [
        condition
        for field in fields
        for condition in (
            {"$eq": ["$$path", {"$literal": field}]},
            {"$eq": [{"$indexOfCP": ["$$path", {"$literal": field + "."}]}, 0]},
        )
    ]}
    return [{"$match": {"$expr": {"$or": [
        {"$ne": ["$operationType", "update"]},
        {"$gt": [{"$size": {"$ifNull": ["$updateDescription.truncatedArrays", []]}}, 0]},
        {"$eq": [{"$size": paths}, 0]},
        {"$anyElementTrue": [{"$map": {
            "input": paths, "as": "path", "in": {"$not": [under_ignored]},
        }}]},
    ]}}}]


class ChangeStreamWatcher:
    """Watches ``watched`` collections and invalidates their cache keys on any change.

    Every watched collection is identified by a WATCH ID that must be unique across the
    watcher. A bare collection name is NOT unique (two databases can each hold a
    ``Content``), so ``DatabaseManagerBase`` uses the bot's registry key (the
    ``bindings.WATCHED_COLLECTIONS`` entry itself, e.g. ``"board_content"``). The same id
    is what ``collection_provider``, ``namespaces``, ``on_change``, ``on_degraded``, the
    task name and the log lines all see.

    Parameters
    ----------
    collection_provider:
        ``callable(watch_id) -> raw async Mongo collection`` (e.g. a closure over a
        ``{watch_id: CollectionManager.collection}`` map).
    cache:
        the ``CacheBackend`` shared by the watched collections' managers, whose entries
        are keyed ``"eos/<database>.<collection>:<...>"`` (see
        ``backend.collection_namespace``). Invalidating here only reaches managers that
        were built on this same backend object.
    watched:
        watch ids to attach a change stream to. Empty => watcher is a no-op
        (pure TTL coherency).
    namespaces:
        optional ``{watch_id: cache key prefix}``, normally each manager's
        ``CollectionManager.cache_namespace``, so a change drops exactly that
        collection's entries. ``DatabaseManagerBase`` always supplies one per id. A
        watch id missing from it is taken to BE a collection name and falls back to
        the pattern ``".<watch_id>:"``: that collection name in EVERY database, which
        can over-invalidate but never leaves a stale entry.
    on_change:
        optional ``callable(watch_id, change_doc)`` invoked after the cache
        namespace is invalidated. Lets side-caches that do not live in the shared
        ``CacheBackend`` (a SetupGate's TimedLRUCache, a typed config wrapper's
        memo) invalidate in the same beat. It may return an awaitable, which is
        awaited. ``change_doc`` is the change event, or ``{"operationType":
        "resync"}`` (``RESYNC``) after a stream came back from an outage, which
        means "drop everything you hold from this collection". Exceptions are
        swallowed and logged.
    on_degraded:
        optional ``callable(watch_id)`` invoked when a collection's stream goes
        down (once per outage of that collection; not when the server ends a
        stream after an "invalidate", which is reopened at once). Lets the owner shorten its
        cache TTL as the cross-process freshness fallback (EcomRebuild pattern:
        300s -> 30s).
    ignore_fields:
        optional ``{watch_id: field names}`` (``CollectionConfig.watch_ignore_fields``).
        An update event whose updated and removed fields are all these fields, or
        paths under them, is skipped: no invalidation, no ``on_change``. That is
        how a bot's own constant counter writes stay out of the cache's way. The
        server already drops such updates (``ignored_update_filter`` is passed to
        ``watch()``), so they cost no event and no document fetch; the same check
        runs again on what arrives.
    full_document:
        the ``full_document`` option every stream is opened with, unless
        ``full_documents`` names the watch id. ``"updateLookup"`` (the default) makes
        the server fetch the whole current document for every update event; ``None``
        leaves it out, so an update event carries only what changed.
    full_documents:
        optional ``{watch_id: full_document option}`` overriding ``full_document`` per
        watch id (``None`` = no lookup). ``DatabaseManagerBase`` fills it from
        ``CollectionConfig.watch_full_document``, so only a collection whose change
        listeners read ``fullDocument`` pays for the lookup.
    pipelines:
        optional ``{watch_id: aggregation stages}`` the server runs on that stream
        before anything else (ahead of the ``ignore_fields`` filter), e.g.
        ``[{"$match": {"operationType": {"$in": ["insert", "update", "replace",
        "delete"]}}}]`` so events nobody acts on never cross the wire. The watcher's
        own handling does not depend on what they let through: a stream the server
        closes after an "invalidate" is still reopened and resynced, and an owner that
        filters out some operation types simply never sees them in ``on_change``.
    """

    def __init__(
        self,
        collection_provider: Callable[[str], object],
        cache: CacheBackend,
        watched: Iterable[str],
        *,
        full_document: Optional[str] = "updateLookup",
        full_documents: Optional[Mapping[str, Optional[str]]] = None,
        on_change: Optional[Callable[[str, dict], Any]] = None,
        on_degraded: Optional[Callable[[str], None]] = None,
        namespaces: Optional[Mapping[str, str]] = None,
        ignore_fields: Optional[Mapping[str, Iterable[str]]] = None,
        pipelines: Optional[Mapping[str, Iterable[dict]]] = None,
    ):
        self._provider = collection_provider
        self._cache = cache
        self._watched = list(watched)
        self._namespaces = dict(namespaces or {})
        self._ignore = {k: tuple(v) for k, v in (ignore_fields or {}).items() if v}
        # watch id -> the whole server-side pipeline: the owner's stages, then the
        # ignore_fields filter.
        self._pipelines: Dict[str, List[dict]] = {}
        for name in set(self._ignore) | set(pipelines or {}):
            stages = list((pipelines or {}).get(name) or ())
            if name in self._ignore:
                stages += ignored_update_filter(self._ignore[name])
            if stages:
                self._pipelines[name] = stages
        self._full_document = full_document
        self._full_documents = dict(full_documents or {})
        self._on_change = on_change
        self._on_degraded = on_degraded
        self._tasks: list[asyncio.Task] = []
        self._stopped = asyncio.Event()
        # watch id -> why its stream is down right now. Empty while every stream is live.
        self._down: Dict[str, str] = {}
        # watch id -> when its current outage began (``_monotonic``), and the ids whose
        # current outage has already had its WARNING.
        self._down_since: Dict[str, float] = {}
        self._outage_warned: set = set()
        # Watch ids whose stream has been open at least once in this watcher's life: an
        # outage of one of those is a real outage, not "change streams are unavailable".
        self._was_live: set = set()
        # Watch ids whose stream the server ended ("invalidate"): resync when reopened.
        self._resync_pending: set = set()

    @property
    def degraded(self) -> bool:
        """True while at least one watched collection has no live change stream (its
        cache then refreshes on TTL expiry only). False again once every stream is back."""
        return bool(self._down)

    async def start(self) -> None:
        """Spawn one watch loop per watch id. Returns immediately."""
        if not self._watched:
            logger.debug("No watched collections; coherency is TTL-only.")
            return
        for name in self._watched:
            self._tasks.append(asyncio.create_task(self._watch_loop(name), name=f"watch:{name}"))
        logger.info(f"ChangeStreamWatcher started for {len(self._tasks)} collection(s).")

    async def _watch_loop(self, name: str) -> None:
        """Keep one collection's change stream open for as long as the watcher runs.

        Every way a stream can fail ends in the same place: the collection is marked down
        (TTL-only), the loop waits out the backoff (cut short by ``stop()``), and tries
        again. Nothing here returns early or raises, except cancellation. The backoff
        resets once a change has been delivered, or once a stream had stayed open for
        ``HEALTHY_STREAM_SECONDS`` (a quiet or fully filtered stream delivers nothing but
        still works), so a stream that opens and dies straight away, or ends at once, is
        retried at a growing pace, never in a tight loop. A stream the server ends after
        an "invalidate" is not an outage: it is reopened after the same backoff, quietly,
        and resynced once it is back.

        After a failure the next stream resumes from the stream's LATEST resume token (it
        also advances on empty batches, see the module docstring), unless that token can
        never work again: then the next stream starts fresh.
        """
        resume_token = None
        # Failed attempts in a row that resumed from ``resume_token`` and got no further.
        token_failures = 0
        delay = RETRY_INITIAL_SECONDS
        while not self._stopped.is_set():
            stream = None
            started_from = resume_token
            opened_at: Optional[float] = None
            reason: Optional[str] = None
            token_unusable = False
            try:
                # Resolved on every attempt, so a provider that fails once (a collection
                # not ready yet) is simply retried like any other failure.
                collection = self._provider(name)
                # pymongo's async watch() is a *coroutine*: it must be awaited before
                # the returned change stream can be used as an async context manager.
                stream = await collection.watch(**self._watch_options(name, resume_token))
                async with stream:
                    logger.debug(f"Watching change stream on {name!r}")
                    opened_at = _monotonic()
                    self._was_live.add(name)
                    if name in self._down:
                        await self._mark_up(name)
                    elif name in self._resync_pending:
                        await self._resync_after_reopen(name)
                    async for change in stream:
                        if self._stopped.is_set():
                            break
                        resume_token = stream.resume_token
                        delay = RETRY_INITIAL_SECONDS
                        if name in self._down_since:
                            self._outage_over(name)
                        if self._only_ignored_fields(name, change):
                            continue
                        await self._invalidate_for(name, change)
                if self._stopped.is_set():
                    break
                # The stream ended without an error: the server closed it after an
                # "invalidate" event (collection dropped or renamed). Such a stream
                # cannot be resumed with resume_after, so the next one starts fresh.
                resume_token = None
                token_failures = 0
                reason = None
            except asyncio.CancelledError:
                raise
            except OperationFailure as e:
                # Not a replica set (40573), no changeStream privilege (13), lost resume
                # token (260/280/286), an event too large to deliver (10334) and the
                # like. Retried all the same: a deployment can become a replica set, a
                # privilege can be granted.
                token_unusable = (e.code in RESUME_TOKEN_LOST_CODES
                                  or e.code in UNDELIVERABLE_EVENT_CODES)
                reason = describe_error(e)
            except PyMongoError as e:
                # Transient (primary stepdown, network blip): resume from the last token.
                reason = describe_error(e)
                token_unusable = False
            except BSONError as e:
                # An event the driver cannot decode (a date out of range, bad BSON): it
                # would be read again on every resume from the same token.
                reason = f"an unreadable change event ({describe_error(e)})"
                token_unusable = True
            except Exception as e:  # never let a watcher crash take down the bot
                reason = f"unexpected {describe_error(e)}"
                logger.debug(f"Change stream on {name!r} failed unexpectedly",
                             exc_info=traceback_for(e))
                token_unusable = False
            if opened_at is not None and _monotonic() - opened_at >= HEALTHY_STREAM_SECONDS:
                # It worked for a good while before this: whatever just happened is a new
                # problem, not the old one again.
                delay = RETRY_INITIAL_SECONDS
                token_failures = 0
                self._outage_over(name)
            if reason is None:
                self._resync_pending.add(name)
                logger.info(f"Change stream on {name!r} was closed by the server (its "
                            f"collection was dropped or renamed); reopening in {delay:.0f}s "
                            f"and dropping its cached data once it is back.")
            else:
                resume_token, token_failures = self._token_after_failure(
                    name, stream, started_from, resume_token, token_failures, token_unusable)
                self._mark_down(name, reason, delay)
            await self._wait(delay)
            delay = min(delay * 2, RETRY_MAX_SECONDS)

    def _watch_options(self, name: str, resume_token: Any) -> dict:
        """The ``watch()`` keyword arguments for watch id ``name``: its full-document
        option, the token to resume after, and the server-side pipeline when it has one
        (its ``pipelines`` stages, then the ``ignore_fields`` filter)."""
        options = {
            "full_document": (self._full_documents[name] if name in self._full_documents
                              else self._full_document),
            "resume_after": resume_token,
        }
        pipeline = self._pipelines.get(name)
        if pipeline:
            options["pipeline"] = pipeline
        return options

    @staticmethod
    def _token_after_failure(name: str, stream: Any, started_from: Any, resume_token: Any,
                             token_failures: int, unusable: bool) -> tuple:
        """The token the next attempt resumes from after a failed one, and the updated
        count of failed attempts in a row from that token.

        ``unusable`` (lost, or pointing before an event that can never be delivered)
        drops the token at once. Otherwise the stream's latest token is kept: pymongo
        moves it on every batch, empty ones included, so an idle or fully filtered
        stream still resumes from where the server got to, not from its last delivered
        event. A token that failed ``MAX_ATTEMPTS_PER_TOKEN`` times in a row without the
        stream getting any further is dropped too: whatever the error, it is not
        going away by resuming there again."""
        if unusable:
            return None, 0
        latest = getattr(stream, "resume_token", None) if stream is not None else None
        if latest is not None:
            resume_token = latest
        if resume_token is None or resume_token != started_from:
            return resume_token, 0
        token_failures += 1
        if token_failures >= MAX_ATTEMPTS_PER_TOKEN:
            logger.info(f"Change stream on {name!r} failed {token_failures} times in a row "
                        f"from the same resume token; the next one starts fresh.")
            return None, 0
        return resume_token, token_failures

    async def _wait(self, seconds: float) -> None:
        """Sleep ``seconds`` unless ``stop()`` is called first."""
        try:
            await asyncio.wait_for(self._stopped.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _mark_down(self, name: str, reason: str, delay: float) -> None:
        """Record that ``name`` has no live stream, and log it by what kind of outage it is.

        A stream that has never been open (change streams unavailable in this deployment)
        logs at WARNING once in the process's life, across every watcher, and at INFO
        after that. A stream that HAD been live logs at INFO when it goes down, and at
        WARNING once per outage when it still has not stayed up ``OUTAGE_WARNING_SECONDS``
        after it first went down, so a blip stays quiet and a real outage is always
        visible. An outage only ends once a reopened stream proves itself (see
        ``_outage_over``), so a stream that keeps reopening and dying at once is one
        outage, not many short ones. Retries while it stays down log at DEBUG."""
        global _warning_logged
        now = _monotonic()
        newly_down = name not in self._down
        self._down[name] = reason
        since = self._down_since.setdefault(name, now)
        if (name in self._was_live and name not in self._outage_warned
                and now - since >= OUTAGE_WARNING_SECONDS):
            self._outage_warned.add(name)
            logger.warning(
                f"Change stream on {name!r} has not stayed up since it went down "
                f"{now - since:.0f}s ago ({reason}). Its cached data refreshes when it "
                f"expires instead of at once until it is back; still retrying (next try "
                f"in {delay:.0f}s).")
            if newly_down:
                self._notify_degraded(name)
            return
        if not newly_down:
            logger.debug(f"Change stream on {name!r} still unavailable ({reason}); "
                         f"next try in {delay:.0f}s.")
            return
        message = (
            f"Change stream on {name!r} unavailable ({reason}). Its cached data now "
            f"refreshes when it expires instead of at once; retrying in the background "
            f"(next try in {delay:.0f}s, backing off to {RETRY_MAX_SECONDS:.0f}s)."
        )
        if name in self._was_live:
            logger.info(message)
        elif not _warning_logged:
            _warning_logged = True
            logger.warning(message)
        else:
            logger.info(message)
        self._notify_degraded(name)

    async def _mark_up(self, name: str) -> None:
        """A stream is open again after an outage: drop the collection's cache once,
        because changes made while it was down may never be delivered."""
        self._down.pop(name, None)
        self._resync_pending.discard(name)
        logger.info(f"Change stream on {name!r} is live again; dropping its cached data once.")
        await self._invalidate_for(name, {"operationType": RESYNC})

    def _outage_over(self, name: str) -> None:
        """The stream has proven itself (a change was delivered, or it stayed open
        ``HEALTHY_STREAM_SECONDS``): its outage, if any, is over, so the next one is
        timed, and warned about, from scratch."""
        self._down_since.pop(name, None)
        self._outage_warned.discard(name)

    async def _resync_after_reopen(self, name: str) -> None:
        """A stream the server ended ("invalidate") is open again: drop the collection's
        cache once, for whatever changed in between. Not an outage, so INFO only."""
        self._resync_pending.discard(name)
        logger.info(f"Change stream on {name!r} reopened; dropping its cached data once.")
        await self._invalidate_for(name, {"operationType": RESYNC})

    def _only_ignored_fields(self, name: str, change: Any) -> bool:
        """True for an update event that changed nothing but ``ignore_fields`` (or paths
        under them): the bot's own counter write, not a settings change."""
        ignored = self._ignore.get(name)
        if not ignored or not isinstance(change, dict):
            return False
        if change.get("operationType") != "update":
            return False
        desc = change.get("updateDescription") or {}
        if desc.get("truncatedArrays"):
            return False
        touched = list((desc.get("updatedFields") or {}).keys()) + list(
            desc.get("removedFields") or [])
        if not touched:
            return False
        return all(
            any(path == f or path.startswith(f + ".") for f in ignored) for path in touched
        )

    def _namespace_for(self, watch_id: str) -> str:
        """The cache key prefix of the collection watched as ``watch_id`` (see
        ``namespaces``); an unmapped id is treated as a collection name."""
        return self._namespaces.get(watch_id) or f".{watch_id}:"

    async def _invalidate_for(self, name: str, change: dict) -> None:
        """Drop cache entries for the changed collection. We invalidate the whole
        collection namespace (cheap) rather than guess per-document keys."""
        removed = await self._cache.ainvalidate(self._namespace_for(name))
        op = change.get("operationType", "?") if isinstance(change, dict) else "?"
        logger.debug(f"Invalidated {removed} cache entr(y/ies) for {name!r} after {op}.")
        if self._on_change is not None:
            try:
                result = self._on_change(name, change if isinstance(change, dict) else {})
                if inspect.isawaitable(result):
                    await result
            except Exception as e:
                logger.error(f"on_change hook failed for {name!r}: {describe_error(e)}", exc_info=traceback_for(e))

    def _notify_degraded(self, name: str) -> None:
        if self._on_degraded is not None:
            try:
                self._on_degraded(name)
            except Exception as e:
                logger.error(f"on_degraded hook failed for {name!r}: {describe_error(e)}", exc_info=traceback_for(e))

    async def stop(self) -> None:
        """Cancel all watch loops."""
        self._stopped.set()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        logger.info("ChangeStreamWatcher stopped.")
