# ---------------------------------------------------------------------------
# VENDORED from runtime_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/runtime_engine/ and run:
#     python tools/sync_runtime_engine.py
# Drift is enforced by:  python tools/sync_runtime_engine.py --check
# ---------------------------------------------------------------------------
"""Stored outbound calls: ask another bot later, and keep asking until it answers.

``client.call`` is the right tool when a member is waiting: it tries now, retries
once, and reports "we do not know" when the other bot is down. Some calls have
nobody waiting on them (a server unlocked a milestone, so another bot should hand
out a reward). Losing one of those to a timeout or a restart is a silent loss, so
this module STORES the request first and keeps sending it until the other bot
gives a verdict.

Opt-in, exactly like the durable idempotency store. A bot that wants an outbox
defines ``build_outbox_store(db_manager)`` in its ``ipc/settings/bindings.py``,
returning the raw driver collection the requests live in. A bot that does not
define it has no outbox: ``start_outbox`` returns False, ``enqueue`` stores
nothing, ``send_or_queue`` makes no call, and nothing else in the IPC engine
changes for it.

The collection (declared by the SEAM in the bot's own collections registry; this
engine never creates collections or indexes):

    _id              the idempotency key (required, unique to the unit of work)
    service          the peer's name in PEERS
    capability       the capability key on that peer
    params           the params, stored exactly as the caller gave them
    kind             the handler key ("" for none)
    created_at       integer Unix seconds
    next_attempt_at  integer Unix seconds
    attempts         unanswered tries so far

    Index: ``next_attempt_at`` ascending (the sweep's due filter). NO TTL: a
    request leaves only when it is answered or older than the max age, and a TTL
    would drop requests that are still owed.

No secret, no URL and nothing else is stored: the peer's address comes from
``PEERS`` at send time.

The rules:

  * The idempotency key is REQUIRED and is the document ``_id``. Enqueuing a key
    that is already stored is a no-op reported as ``ALREADY_QUEUED``: it never
    stores a second request and never overwrites the stored params. Every send,
    first or fiftieth, carries that same key, so the provider replays its answer
    instead of doing the work twice - but ONLY while the provider still holds
    that answer. The provider's idempotency store keeps it 24 h by default
    (``idempotency.DEFAULT_TTL_SECONDS``), or only in memory until a restart when
    its seam builds no durable store, while this outbox resends for up to
    ``OUTBOX_MAX_AGE_SECONDS`` (30 days). A request whose answer was lost (the
    call timed out after the provider did the work) and that is resent after
    the provider forgot it is done AGAIN. So a capability fed from an outbox
    must hold the line itself: dedupe on its own stored record of the unit of
    work (keyed by the idempotency key or the work's own identity), or run on a
    durable idempotency store whose TTL is at least the caller's
    ``OUTBOX_MAX_AGE_SECONDS``. The wiring round has to meet this contract.
  * A VERDICT is an HTTP 200 answer: ok, or a capability's rejection. Only a
    verdict removes a request. ``client.call`` also marks HTTP 400, 401 and 404
    ``answered`` (it must not retry them), but those come from the provider's
    engine (wrong secret, caller not allowed, capability not deployed yet,
    unreadable request), so the work was not done: the outbox keeps the request
    and backs it off like any unanswered try, so it goes through once the
    config or deploy is fixed (or is dropped at the max age with its error
    line). ``send_or_queue`` returns such a result with ``answered`` False and
    its code kept, so for its caller ``answered`` always means "a verdict came
    and the request is gone".
  * ``send_or_queue`` stores FIRST, then tries once now. A verdict removes the
    request and is returned. No verdict leaves it stored for the sweep. If the
    store write fails, NO call is made: an unstored call could not be retried,
    so the caller gets ``Reason.NOT_QUEUED`` and knows.
  * The sweep (``start_outbox`` / ``stop_outbox``, beside the listener) takes due
    requests oldest first (``created_at``, then ``_id``) in bounded batches.
    A verdict: removed, then handed to the handler registered for its ``kind``.
    No verdict: ``attempts`` + 1 and ``next_attempt_at`` backs off, 60 s
    doubling, capped at 6 h. Older than the max age: removed with ONE error log
    line naming service, capability, kind and key.
  * Handlers run only for requests the SWEEP got an answer for; the caller of
    ``send_or_queue`` reads its own answer from the return value. A handler is
    called once the request is removed, so a handler that raises is logged by
    exception type and never re-queues anything. Rare overlap: if the removal
    after ``send_or_queue``'s answer fails, the request stays stored and the
    sweep later sends it again (the provider replays the same answer) and calls
    the handler, so a handler must be safe for a request whose caller already
    saw the answer. Shutdown: ``stop_outbox`` cancels the sweep. A cancel that
    lands while the sweep removes an answered request, or while its handler
    runs, ends that request's handling there - the request is already gone, so
    its handler is skipped or cut short and never runs again. A handler must
    therefore be short and must not be the only record of anything that has to
    happen; the provider's own verdict (the work it did) is never affected.
  * No double send. A key being sent right now (by ``send_or_queue`` or by the
    sweep) is not sent again by the other until that send has finished. The
    guard is IN-PROCESS on purpose: every bot runs one process per environment
    (the entrypoint's ``SingletonLock``), so a set of keys in memory is enough.
    Two processes sharing one collection would need a stored claim instead.
    The sweep reads a batch and then awaits each request in turn, so before it
    sends one it takes the guard and RE-READS it: a request already answered
    (gone) or rescheduled (no longer due) in the meantime is skipped, never sent
    from the stale copy. A second ``send_or_queue`` for a key whose first store
    is still being written waits for that store's outcome: not stored is
    ``Reason.NOT_QUEUED``, stored is ``Reason.STILL_QUEUED``.
  * Every stored write and remove runs through ``_finish_despite_cancel``, with
    the driver call made INSIDE the guarded coroutine (``_invoke``), so a call
    that raises at once is a storage failure like any other: a shutdown that
    cancels the task mid-write waits for the write to finish, so its outcome is
    known, and the cancel is raised once the bookkeeping is done.
  * Storage failures never raise into the caller: ``enqueue`` and
    ``send_or_queue`` log the exception TYPE and report it in the return value.
    A cancellation is not a storage failure and still propagates.
  * Logs name service, capability, kind and key only. Never params, member ids,
    URLs or the shared secret.

``send_or_queue``'s ``wait`` is handed to ``client.call`` as its ``timeout``. The
client's own rule still applies: a call with an idempotency key that gets no
answer is retried once, so the longest wait is about ``2 * wait + 0.25`` s.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from storage.log import get_logger

from . import client as _client_module
from . import config
from .protocol import IpcResult, Reason, is_engine_code, unanswered

logger = get_logger("IPC")

# What ``enqueue`` reports.
QUEUED = "queued"                  # stored now
ALREADY_QUEUED = "already_queued"  # the key was already stored; nothing changed
NOT_QUEUED = "not_queued"          # nothing stored (no outbox, bad input, store failure)

DEFAULT_SWEEP_SECONDS = 60.0
DEFAULT_MAX_AGE_SECONDS = 30 * 24 * 3600
DEFAULT_WAIT_SECONDS = 5.0
BATCH_SIZE = 25
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 6 * 3600

_NOT_QUEUED_TEXT = "The request could not be saved, so it was not sent."
_STILL_QUEUED_TEXT = "The request is saved and will be sent again until it is answered."


@dataclass(frozen=True)
class OutboxRequest:
    """One stored request, as a handler receives it."""

    key: str
    service: str
    capability: str
    params: Dict[str, Any] = field(default_factory=dict)
    kind: str = ""
    created_at: int = 0
    attempts: int = 0


OutboxHandler = Callable[[OutboxRequest, IpcResult], Awaitable[Any]]

_handlers: Dict[str, OutboxHandler] = {}


def register_outbox_handler(kind: str, handler: OutboxHandler) -> None:
    """Call ``handler(request, result)`` for every answered request of ``kind``.

    Register at cog setup. A later registration for the same kind replaces the
    earlier one. Requests with no handler for their kind are still removed once
    answered.
    """
    _handlers[str(kind)] = handler


def _is_verdict(result: IpcResult) -> bool:
    """True only for the provider's own verdict (HTTP 200: ok, or a rejection).

    ``client.call`` also marks HTTP 400, 401 and 404 ``answered`` so that it does
    not retry them, but those come from the provider's ENGINE (a wrong secret, a
    caller not allowed, a capability not deployed yet, a request it cannot
    read), not from the capability, so no verdict was reached and the work was
    not done. Their codes are engine codes (``unauthorized``, ``bad_request``,
    ``unknown_capability`` or ``http_<status>``), and a capability's own codes
    never are, so the outbox keeps such a request and keeps sending it until a
    real verdict or the max age.
    """
    return bool(result.answered) and not is_engine_code(result.code)


def _no_verdict(result: IpcResult) -> IpcResult:
    """``result`` with ``answered`` False when it is not a verdict, code kept."""
    if result.answered and not _is_verdict(result):
        return IpcResult(ok=False, code=result.code, reason=result.reason, answered=False)
    return result


def retry_delay(attempts: int) -> int:
    """Seconds to wait after ``attempts`` unanswered tries: 60 doubling, 6 h cap."""
    n = max(1, int(attempts))
    if n > 20:  # 60 * 2**19 is far past the cap already
        return RETRY_MAX_SECONDS
    return min(RETRY_BASE_SECONDS * 2 ** (n - 1), RETRY_MAX_SECONDS)


async def _finish_despite_cancel(awaitable: Awaitable[Any]) -> Tuple["asyncio.Future[Any]", bool]:
    """Run ``awaitable`` to the end even if the calling task is cancelled.

    Returns the finished future (read it with ``result()``) and True when a
    cancel arrived meanwhile; the caller raises ``CancelledError`` itself once
    its bookkeeping is done. ``asyncio.wait`` never cancels what it waits on, so
    the write carries on. Same technique as TheHost's bot-owned
    ``commands/games/cancel_safe.py``; the engine cannot import a bot's code.
    """
    future = asyncio.ensure_future(awaitable)
    cancelled = False
    while not future.done():
        try:
            await asyncio.wait({future})
        except asyncio.CancelledError:
            cancelled = True
    return future, cancelled


async def _invoke(make: Callable[[], Any]) -> Any:
    """Make the driver call INSIDE the coroutine handed to the cancel-safe wrapper.

    A collection method that raises when called, or returns something that is
    not awaitable, then fails inside the future and is handled like any other
    storage error, instead of escaping into the caller.
    """
    return await make()


def _err(exc: BaseException) -> str:
    return type(exc).__name__


class Outbox:
    """The stored queue over one collection. ``start_outbox`` builds the process one."""

    def __init__(
        self,
        collection: Any,
        *,
        client_getter: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.time,
        sweep_seconds: float = DEFAULT_SWEEP_SECONDS,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
        batch_size: int = BATCH_SIZE,
        handlers: Optional[Dict[str, OutboxHandler]] = None,
    ):
        self._col = collection
        self._client_getter = client_getter or (lambda: _client_module.get_client())
        self._clock = clock
        self._sweep_seconds = max(1.0, float(sweep_seconds))
        self._max_age = max(1, int(max_age_seconds))
        self._batch = max(1, int(batch_size))
        self._handlers = _handlers if handlers is None else handlers
        self._in_flight: set[str] = set()
        # key -> future resolved True/False once send_or_queue's store is known,
        # so a second caller for that key never hears "saved" for a failed store.
        self._storing: Dict[str, "asyncio.Future[bool]"] = {}
        self._task: Optional[asyncio.Task] = None

    def _now(self) -> int:
        return int(self._clock())

    # ---- storing ----

    async def _store(
        self, service: Any, capability: Any, params: Any, key: Any, kind: Any,
        outcome: "Optional[asyncio.Future[bool]]" = None,
    ) -> str:
        """Store one request. Returns QUEUED, ALREADY_QUEUED or NOT_QUEUED.

        ``outcome``, when given, is resolved with "is it stored" as soon as that
        is known, before a cancel that arrived during the write is raised.
        """
        def known(status: str) -> str:
            if outcome is not None and not outcome.done():
                outcome.set_result(status != NOT_QUEUED)
            return status

        if params is None:
            params = {}
        key = str(key).strip() if key is not None else ""
        service = str(service).strip() if service is not None else ""
        capability = str(capability).strip() if capability is not None else ""
        if not key or not service or not capability or not isinstance(params, dict):
            logger.error(
                f"IPC outbox refused a request for {service or '?'}/{capability or '?'} "
                f"(key={key or None!r}): a service, a capability, an idempotency key "
                f"and a params object are all required"
            )
            return known(NOT_QUEUED)
        now = self._now()
        doc = {
            "service": service,
            "capability": capability,
            "params": dict(params),
            "kind": str(kind or ""),
            "created_at": now,
            "next_attempt_at": now,
            "attempts": 0,
        }
        future, cancelled = await _finish_despite_cancel(_invoke(
            lambda: self._col.update_one({"_id": key}, {"$setOnInsert": doc}, upsert=True)
        ))
        try:
            written = future.result()
        except Exception as exc:
            if _err(exc) == "DuplicateKeyError":
                # Two upserts raced on the same _id and the other one stored it.
                status = ALREADY_QUEUED
            else:
                logger.warning(
                    f"IPC outbox could not store {service}/{capability} "
                    f"(key={key!r}): {_err(exc)}"
                )
                status = NOT_QUEUED
        else:
            status = QUEUED if getattr(written, "upserted_id", None) is not None else ALREADY_QUEUED
        known(status)
        if cancelled:
            raise asyncio.CancelledError()
        return status

    async def enqueue(
        self,
        service: str,
        capability: str,
        params: Optional[Dict[str, Any]],
        *,
        idempotency_key: str,
        kind: str = "",
    ) -> str:
        """Store one request for the sweep. Never raises for a storage failure."""
        return await self._store(service, capability, params, idempotency_key, kind)

    async def _remove(self, key: str, where: str) -> bool:
        """Delete a stored request. True when the delete went through."""
        future, cancelled = await _finish_despite_cancel(
            _invoke(lambda: self._col.delete_one({"_id": key}))
        )
        try:
            future.result()
            removed = True
        except Exception as exc:
            logger.warning(f"IPC outbox could not remove key={key!r} after {where}: {_err(exc)}")
            removed = False
        if cancelled:
            raise asyncio.CancelledError()
        return removed

    async def _back_off(self, key: str, attempts: int) -> None:
        """Record one more unanswered try and push the next one back."""
        delay = retry_delay(attempts)
        future, cancelled = await _finish_despite_cancel(_invoke(
            lambda: self._col.update_one(
                {"_id": key},
                {"$set": {"attempts": int(attempts), "next_attempt_at": self._now() + delay}},
            )
        ))
        try:
            future.result()
        except Exception as exc:
            logger.warning(f"IPC outbox could not reschedule key={key!r}: {_err(exc)}")
        if cancelled:
            raise asyncio.CancelledError()

    async def _call(
        self, service: str, capability: str, params: Dict[str, Any], key: str,
        timeout: Optional[float],
    ) -> IpcResult:
        try:
            return await self._client_getter().call(
                service, capability, params, idempotency_key=key, timeout=timeout
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # client.call never raises by contract; a broken client is still no answer,
            # and nothing says whether the request had been sent.
            logger.error(f"IPC outbox call {service}/{capability} (key={key!r}) raised {_err(exc)}")
            return unanswered(Reason.UNCLEAR, "That service gave no readable answer.")

    # ---- send now, keep if unanswered ----

    async def send_or_queue(
        self,
        service: str,
        capability: str,
        params: Optional[Dict[str, Any]],
        *,
        idempotency_key: str,
        kind: str = "",
        wait: float = DEFAULT_WAIT_SECONDS,
    ) -> IpcResult:
        """Store the request, then try it once now. Never raises for a storage failure.

        A verdict (HTTP 200: ok or a rejection): the request is removed and the
        answer returned. No verdict: it stays stored for the sweep and the result
        is returned with ``answered`` False (an engine refusal such as HTTP 401 or
        404 keeps its code but is not a verdict, see ``_is_verdict``). ``Reason.NOT_QUEUED``: nothing was stored and no call
        was made (also for a second caller whose key's first store, still being
        written when it arrived, failed). ``Reason.STILL_QUEUED``: it is stored
        but this call did not send it (another task is sending that key right
        now, or the key was already stored and the stored copy could not be
        read); the sweep keeps sending it.

        When the key was already stored, the STORED request is sent, never the
        params of this call, so a duplicate cannot do different work.
        """
        key = str(idempotency_key).strip() if idempotency_key is not None else ""
        if key and key in self._in_flight:
            pending = self._storing.get(key)
            if pending is not None:
                # The other caller is still STORING this key: only its outcome
                # says whether anything is saved.
                try:
                    stored = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    stored = False
                if not stored:
                    return unanswered(Reason.NOT_QUEUED, _NOT_QUEUED_TEXT)
            logger.info(f"IPC outbox key={key!r} is already being sent - not sending it twice")
            return unanswered(Reason.STILL_QUEUED, _STILL_QUEUED_TEXT)
        storing: "Optional[asyncio.Future[bool]]" = None
        if key:
            self._in_flight.add(key)
            storing = asyncio.get_running_loop().create_future()
            self._storing[key] = storing
        try:
            try:
                status = await self._store(service, capability, params, key, kind, outcome=storing)
            finally:
                if storing is not None:
                    if not storing.done():
                        storing.set_result(False)
                    self._storing.pop(key, None)
            if status == NOT_QUEUED:
                return unanswered(Reason.NOT_QUEUED, _NOT_QUEUED_TEXT)
            attempts = 0
            send_service = str(service).strip()
            send_capability = str(capability).strip()
            send_params = dict(params or {})
            if status == ALREADY_QUEUED:
                stored = await self._read(key)
                if stored is None:
                    return unanswered(Reason.STILL_QUEUED, _STILL_QUEUED_TEXT)
                send_service = stored["service"]
                send_capability = stored["capability"]
                send_params = stored["params"]
                attempts = stored["attempts"]
            result = _no_verdict(
                await self._call(send_service, send_capability, send_params, key, wait)
            )
            if result.answered:
                await self._remove(key, "an answer")
            else:
                await self._back_off(key, attempts + 1)
            return result
        finally:
            if key:
                self._in_flight.discard(key)

    async def _read(self, key: str) -> Optional[Dict[str, Any]]:
        """The stored request for ``key``, checked, or None when unreadable."""
        try:
            doc = await self._col.find_one({"_id": key})
        except Exception as exc:
            logger.warning(f"IPC outbox could not read key={key!r}: {_err(exc)}")
            return None
        if not isinstance(doc, dict):
            return None
        service, capability, params = doc.get("service"), doc.get("capability"), doc.get("params")
        if not isinstance(service, str) or not service or not isinstance(capability, str) \
                or not capability or not isinstance(params, dict):
            return None
        try:
            attempts = max(0, int(doc.get("attempts") or 0))
        except (TypeError, ValueError):
            attempts = 0
        return {"service": service, "capability": capability, "params": params,
                "attempts": attempts}

    # ---- the sweep ----

    async def _due(self, now: int) -> list:
        cursor = self._col.find(
            {"next_attempt_at": {"$lte": now}},
            sort=[("created_at", 1), ("_id", 1)],
            limit=self._batch,
        )
        return list(await cursor.to_list(length=self._batch))

    async def sweep_once(self) -> Dict[str, int]:
        """One pass over the due requests. Returns counts for logs and tests."""
        counts = {"answered": 0, "retried": 0, "dropped": 0, "skipped": 0, "malformed": 0}
        now = self._now()
        try:
            docs = await self._due(now)
        except Exception as exc:
            logger.warning(f"IPC outbox sweep could not read due requests: {_err(exc)}")
            return counts
        for listed in docs:
            key = str(listed.get("_id") or "")
            if not key or key in self._in_flight:
                counts["skipped"] += 1
                continue
            self._in_flight.add(key)
            try:
                # The batch was read before the awaits of the items ahead of this
                # one; send_or_queue may have answered (removed) or backed off this
                # key meanwhile. Re-read it now that it is guarded, and send only
                # what is still stored and still due.
                readable, doc = await self._fresh(key)
                if not readable or doc is None or not self._still_due(doc, now):
                    counts["skipped"] += 1
                    continue
                await self._sweep_one(doc, key, now, counts)
            finally:
                self._in_flight.discard(key)
        if any(counts.values()):
            logger.debug(f"IPC outbox sweep: {counts}")
        return counts

    async def _fresh(self, key: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """(readable, document) for ``key``; document None when it is gone."""
        try:
            doc = await self._col.find_one({"_id": key})
        except Exception as exc:
            logger.warning(f"IPC outbox sweep could not re-read key={key!r}: {_err(exc)}")
            return False, None
        return True, doc if isinstance(doc, dict) else None

    @staticmethod
    def _still_due(doc: Dict[str, Any], now: int) -> bool:
        try:
            return int(doc.get("next_attempt_at") or 0) <= now
        except (TypeError, ValueError):
            return True  # unreadable time: let _sweep_one judge the document

    async def _sweep_one(self, doc: Dict[str, Any], key: str, now: int, counts: Dict[str, int]) -> None:
        service = doc.get("service")
        capability = doc.get("capability")
        params = doc.get("params")
        kind = str(doc.get("kind") or "")
        if not isinstance(service, str) or not service or not isinstance(capability, str) \
                or not capability or not isinstance(params, dict):
            logger.error(f"IPC outbox removed malformed request key={key!r}: it cannot be sent")
            await self._remove(key, "finding it malformed")
            counts["malformed"] += 1
            return
        try:
            created_at = int(doc.get("created_at") or 0)
        except (TypeError, ValueError):
            created_at = 0
        if now - created_at >= self._max_age:
            logger.error(
                f"IPC outbox gave up on {service}/{capability} kind={kind!r} key={key!r}: "
                f"no answer within {self._max_age} s"
            )
            await self._remove(key, "giving up")
            counts["dropped"] += 1
            return
        try:
            attempts = max(0, int(doc.get("attempts") or 0))
        except (TypeError, ValueError):
            attempts = 0
        result = await self._call(service, capability, params, key, None)
        if not _is_verdict(result):
            await self._back_off(key, attempts + 1)
            counts["retried"] += 1
            return
        counts["answered"] += 1
        if not await self._remove(key, "an answer"):
            # Still stored, so the next sweep sends it again and the provider
            # replays this answer; the handler runs then, never twice.
            return
        handler = self._handlers.get(kind)
        if handler is None:
            return
        request = OutboxRequest(
            key=key, service=service, capability=capability, params=dict(params),
            kind=kind, created_at=created_at, attempts=attempts,
        )
        try:
            await handler(request, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"IPC outbox handler for kind={kind!r} (key={key!r}) raised {_err(exc)}")

    async def _run(self) -> None:
        while True:
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"IPC outbox sweep failed: {_err(exc)}")
            await asyncio.sleep(self._sweep_seconds)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="ipc-outbox-sweep")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error(f"IPC outbox sweep ended with {_err(exc)}")

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()


_outbox: Optional[Outbox] = None


def get_outbox() -> Optional[Outbox]:
    """The process outbox, or None when this bot has none (or it is not started)."""
    return _outbox


async def start_outbox(db_manager: Any = None) -> bool:
    """Build the outbox from the seam and start its sweep. False when there is none.

    Call from the entrypoint beside ``start_ipc_server``, before anything
    enqueues. Never raises: a bot that cannot run its outbox still starts.
    """
    global _outbox
    if _outbox is not None:
        logger.warning("IPC outbox is already running")
        _outbox.start()
        return True
    collection = config.build_outbox_store(db_manager)
    if collection is None:
        logger.debug("IPC outbox not started - no build_outbox_store in the bindings seam")
        return False
    _outbox = Outbox(
        collection,
        sweep_seconds=config.outbox_sweep_seconds(),
        max_age_seconds=config.outbox_max_age_seconds(),
    )
    _outbox.start()
    logger.info("IPC outbox started")
    return True


async def stop_outbox() -> None:
    """Stop the sweep, letting a write in progress finish. Safe when never started.

    The outbox stays usable for ``enqueue`` after this, so a request stored during
    shutdown is sent by the next start.
    """
    if _outbox is None:
        return
    await _outbox.stop()
    logger.info("IPC outbox sweep stopped")


async def enqueue(
    service: str,
    capability: str,
    params: Optional[Dict[str, Any]],
    *,
    idempotency_key: str,
    kind: str = "",
) -> str:
    """Store a request for the sweep. QUEUED, ALREADY_QUEUED or NOT_QUEUED."""
    if _outbox is None:
        logger.error(
            f"IPC outbox is not configured - {service}/{capability} "
            f"(key={idempotency_key!r}) was not stored"
        )
        return NOT_QUEUED
    return await _outbox.enqueue(
        service, capability, params, idempotency_key=idempotency_key, kind=kind
    )


async def send_or_queue(
    service: str,
    capability: str,
    params: Optional[Dict[str, Any]],
    *,
    idempotency_key: str,
    kind: str = "",
    wait: float = DEFAULT_WAIT_SECONDS,
) -> IpcResult:
    """Store, then try once now. See ``Outbox.send_or_queue``."""
    if _outbox is None:
        logger.error(
            f"IPC outbox is not configured - {service}/{capability} "
            f"(key={idempotency_key!r}) was not stored or sent"
        )
        return unanswered(Reason.NOT_QUEUED, _NOT_QUEUED_TEXT)
    return await _outbox.send_or_queue(
        service, capability, params, idempotency_key=idempotency_key, kind=kind, wait=wait
    )


def reset_outbox() -> None:
    """Forget the process outbox and every handler. Tests only."""
    global _outbox
    _outbox = None
    _handlers.clear()


__all__ = [
    "ALREADY_QUEUED",
    "DEFAULT_MAX_AGE_SECONDS",
    "DEFAULT_SWEEP_SECONDS",
    "NOT_QUEUED",
    "Outbox",
    "OutboxRequest",
    "QUEUED",
    "enqueue",
    "get_outbox",
    "register_outbox_handler",
    "retry_delay",
    "send_or_queue",
    "start_outbox",
    "stop_outbox",
]
