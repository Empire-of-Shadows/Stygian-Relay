# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""UsageCounter - how often each command and component is used, per server per day.

Counts are kept in memory and flushed to MongoDB every ``flush_interval`` seconds (30 by
default) and once more on ``close()``, so a click is never a database round trip. Each flush
is one ``update_one(..., upsert=True)`` per (guild, UTC day) that has new counts, on this
document:

    guild_id       str            the server's id (the ecosystem convention: ids as strings)
    date           "YYYY-MM-DD"   the UTC day
    total          int            every counted command and component use that day
    commands       {name: int}    per command, keyed by ``safe_key(qualified_name)``
    components     {name: int}    per component, keyed by ``safe_key(stable usage name)``
    features       {name: int}    per feature metric, keyed by ``feature_usage_name``
    feature_total  int            every feature count that day, however it was recorded
    event_total    int            the feature counts recorded as events (see below)
    expires_at     datetime       the day + ``RETENTION_DAYS``, for a TTL index (expireAfterSeconds=0)

The engine ``CollectionManager.update_one`` also stamps ``updated_at`` on every write.

Interactions and events. A bot may map a command or component to a feature as well, so one
click lands in ``total`` AND in ``features``; ``total + feature_total`` therefore counts that
click twice. Such a mapped feature is recorded with ``record_feature(..., event=False)``. A
feature recorded by a domain hook (a scheduled post, a forwarded copy, a quote saved, a
prestige applied) is an event with no click of its own in ``total``; ``record_feature``
counts it in ``event_total`` too (``event=True``, the default). ``total + event_total`` is one
unit: every interaction and every event, each once. A hook that fires because of a click
already in ``total`` (the add-quote form's submit click, then ``quotes:added`` once the quote
is saved) is intended: the click and the outcome are two different things, each counted once.
A document written before ``event_total`` existed simply has none (read it as 0).

Nothing about a person is recorded: not who used a feature, not in which channel, not the
message. ``record`` takes a guild id, a kind and a name and nothing else.

Exactness, honestly. ``$inc`` is not idempotent, so a write the server applied but whose
acknowledgement never arrived can be applied again. The paths that can count HIGH:

1. Engine retry. ``CollectionManager.update_one`` is ``@with_retry(max_retries=3)``:
   ``backoff`` with ``max_tries=3`` is three attempts in total (waits of 1 s then 2 s, each
   plus up to 1 s of jitter), taken on a ``ConnectionFailure`` or a server error labelled
   retryable. Each attempt is a new operation the server cannot recognise, so one call can
   apply the same counts up to three times. (pymongo's own ``retryWrites`` retry inside one
   attempt carries the same transaction number and IS de-duplicated on a replica set.)
2. Next-flush resend. A call that ends in any error keeps its counts here and sends them again
   on the next flush. So one (guild, day) that needs k flushes before a write is acknowledged
   can be applied up to 3k times in the worst case; the common case, one lost acknowledgement
   followed by a clean attempt, is twice.
3. Shutdown timeout. ``close()`` never cancels a flush that is mid-write unless its timeout
   runs out; if it does, that write's counts are put back and the final flush sends them
   again, so if the server had applied the abandoned write they count twice.

The paths that can count LOW: counts recorded since the last flush are lost if the process
dies without ``close()`` (a crash or a kill, at most ``flush_interval`` seconds of them) or if
``close()``'s final flush runs out of time; and uses refused by the name or bucket caps.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from ..logging_compat import get_logger
from .naming import feature_usage_name, safe_key

logger = get_logger("UsageCounter")

#: The kinds ``record`` accepts, mapped to the document field each one counts under.
KIND_COMMAND = "command"
KIND_COMPONENT = "component"
KIND_FEATURE = "feature"
KIND_FIELDS: Dict[str, str] = {
    KIND_COMMAND: "commands",
    KIND_COMPONENT: "components",
    KIND_FEATURE: "features",
}
_INTERACTION_FIELDS = ("commands", "components")
#: Pending-count field mirroring the feature counts that are events: summed into
#: ``event_total`` at flush, never written per name (the names are already in ``features``).
EVENTS_FIELD = "events"

DEFAULT_FLUSH_INTERVAL = 30.0
#: Distinct names accepted per kind per process. A bot has a few dozen; a runaway naming rule
#: would otherwise grow every day's document (and this process) without bound.
MAX_NAMES_PER_KIND = 500
#: Pending (guild, day) buckets held between flushes. A healthy flush empties them every 30
#: seconds; this only bites while MongoDB is unreachable for a long time.
MAX_PENDING_BUCKETS = 5000
#: How long a day's document is kept (the TTL index reads ``expires_at``).
RETENTION_DAYS = 400
#: The most ``close()`` waits, in seconds, for an in-flight flush and the final flush together.
DEFAULT_CLOSE_TIMEOUT = 15.0

_Bucket = Tuple[str, str]                  # (guild_id, "YYYY-MM-DD")
_Counts = Dict[str, Dict[str, int]]        # {"commands": {key: n}, "components": {key: n}, ...}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_day(moment: datetime) -> str:
    """The UTC calendar day of ``moment`` as ``YYYY-MM-DD`` (a naive datetime is taken as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d")


def expires_at_for(day: str) -> datetime:
    """Midnight UTC at the start of ``day``, plus ``RETENTION_DAYS``."""
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return start + timedelta(days=RETENTION_DAYS)


def usage_update(day: str, counts: _Counts) -> Optional[Dict[str, Any]]:
    """The update document for one (guild, day) flush, or None when there is nothing to add.

    ``$inc`` of ``commands.<key>``, ``components.<key>``, and ``features.<key>`` plus
    ``total`` (sum of commands + components), ``feature_total`` (sum of features, kept
    separate so a command that also fires a domain feature event is never double-counted)
    and ``event_total`` (sum of the feature counts recorded as events, see the module
    docstring). ``$setOnInsert`` stamps ``expires_at``. ``guild_id`` and ``date`` come from
    the upsert filter.
    """
    inc: Dict[str, int] = {}
    interaction_total = 0
    feature_total = 0
    for field in KIND_FIELDS.values():
        for key, amount in (counts.get(field) or {}).items():
            if amount:
                inc[f"{field}.{key}"] = amount
                if field in _INTERACTION_FIELDS:
                    interaction_total += amount
                else:
                    feature_total += amount
    if not interaction_total and not feature_total:
        return None
    if interaction_total:
        inc["total"] = interaction_total
    if feature_total:
        inc["feature_total"] = feature_total
    event_total = sum(amount for amount in (counts.get(EVENTS_FIELD) or {}).values() if amount)
    if event_total:
        inc["event_total"] = event_total
    return {"$inc": inc, "$setOnInsert": {"expires_at": expires_at_for(day)}}


class UsageCounter:
    """In-memory per-server, per-day usage counts with a periodic flush.

    Args:
        collection: the engine ``CollectionManager`` of the bot's ``usage_daily`` collection
            (anything with the same ``update_one(filter, update, upsert=...)`` coroutine).
        flush_interval: seconds between background flushes.
        max_names_per_kind: distinct names accepted per kind for the life of the process.
        max_pending_buckets: (guild, day) buckets held between flushes.
        clock: returns the current time; the UTC day is taken from it at ``record`` time.
    """

    def __init__(
        self,
        collection: Any,
        *,
        flush_interval: float = DEFAULT_FLUSH_INTERVAL,
        max_names_per_kind: int = MAX_NAMES_PER_KIND,
        max_pending_buckets: int = MAX_PENDING_BUCKETS,
        clock: Optional[Callable[[], datetime]] = None,
    ):
        self._collection = collection
        self.flush_interval = flush_interval
        self.max_names_per_kind = max_names_per_kind
        self.max_pending_buckets = max_pending_buckets
        self._clock = clock or _utc_now

        self._pending: Dict[_Bucket, _Counts] = {}
        # Names ever accepted, per kind. Never shrinks, so the cap is per process.
        self._names: Dict[str, set] = {kind: set() for kind in KIND_FIELDS}
        self._names_full_warned: set = set()
        self._buckets_full_warned = False
        self._record_error_warned = False

        self._flush_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        # Set by close(): the loop checks it between flushes, so a write is never cut off.
        self._stop = asyncio.Event()

        self.stats: Dict[str, int] = {
            "recorded": 0,
            "dropped_names": 0,
            "dropped_buckets": 0,
            "flushed_buckets": 0,
            "failed_flushes": 0,
        }

    # -- recording ------------------------------------------------------------

    def record(self, guild_id: Any, kind: str, name: Any, *, count: int = 1) -> bool:
        """Count one (or ``count``) use(s). Synchronous and cheap; never raises.

        Returns True when the use was counted. Not counted (False): no guild (a DM), an
        unknown ``kind``, a non-positive ``count``, a name ``safe_key`` rejects, a new name
        past the per-kind cap, or a new (guild, day) past the pending-bucket cap. A feature
        counted here is not an event (use ``record_feature`` for one).
        """
        return self._guarded_record(guild_id, kind, name, count=count, event=False)

    def record_feature(
        self,
        guild_id: Any,
        feature: Any,
        metric: Any = "use",
        *,
        count: int = 1,
        event: bool = True,
    ) -> bool:
        """Count one (or ``count``) use(s) of a named feature and sub-metric.

        Like ``record(guild_id, KIND_FEATURE, feature_usage_name(feature, metric))``, and with
        ``event`` True (the default, a domain hook) also counted in ``event_total``. Pass
        ``event=False`` for a feature a command or component map records for a click that
        ``record`` already counted in ``total``. Synchronous, cheap, and never raises.
        """
        key = feature_usage_name(feature, metric)
        if key is None:
            return False
        return self._guarded_record(guild_id, KIND_FEATURE, key, count=count, event=bool(event))

    def _guarded_record(self, guild_id: Any, kind: str, name: Any, *, count: int,
                        event: bool) -> bool:
        try:
            return self._record(guild_id, kind, name, count=count, event=event)
        except Exception as exc:  # pragma: no cover - defensive: record must never raise
            if not self._record_error_warned:
                self._record_error_warned = True
                logger.warning(f"Usage record failed ({type(exc).__name__}); use not counted")
            return False

    def _record(self, guild_id: Any, kind: str, name: Any, *, count: int = 1,
                event: bool = False) -> bool:
        if guild_id is None or kind not in KIND_FIELDS:
            return False
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            return False
        gid = str(guild_id).strip()
        if not gid.isdigit():
            return False
        key = safe_key(name)
        if key is None:
            return False

        # The bucket cap is checked first, so a use it refuses never takes a name slot.
        bucket = (gid, utc_day(self._clock()))
        counts = self._pending.get(bucket)
        if counts is None and len(self._pending) >= self.max_pending_buckets:
            self.stats["dropped_buckets"] += 1
            if not self._buckets_full_warned:
                self._buckets_full_warned = True
                logger.warning(
                    f"Usage counter holds {len(self._pending)} unflushed server-days, the "
                    f"cap; uses for new ones are not counted until a flush succeeds"
                )
            return False

        accepted = self._names[kind]
        if key not in accepted:
            if len(accepted) >= self.max_names_per_kind:
                self.stats["dropped_names"] += 1
                if kind not in self._names_full_warned:
                    self._names_full_warned.add(kind)
                    logger.warning(
                        f"Usage names for kind={kind} reached the cap of "
                        f"{self.max_names_per_kind}; new names are not counted"
                    )
                return False
            accepted.add(key)

        if counts is None:
            counts = self._pending[bucket] = {field: {} for field in KIND_FIELDS.values()}
        field_counts = counts[KIND_FIELDS[kind]]
        field_counts[key] = field_counts.get(key, 0) + count
        if event and kind == KIND_FEATURE:
            event_counts = counts.setdefault(EVENTS_FIELD, {})
            event_counts[key] = event_counts.get(key, 0) + count
        self.stats["recorded"] += count
        return True

    @property
    def pending_buckets(self) -> int:
        return len(self._pending)

    def pending_snapshot(self) -> Dict[_Bucket, _Counts]:
        """A copy of the unflushed counts (for diagnostics and tests)."""
        return {b: {f: dict(c) for f, c in counts.items()} for b, counts in self._pending.items()}

    # -- flushing ---------------------------------------------------------------

    def _keep(self, bucket: _Bucket, counts: _Counts) -> None:
        """Put unwritten counts back so the next flush sends them. Never drops: a bucket
        that was accepted once is always kept, even past the pending cap."""
        target = self._pending.setdefault(bucket, {field: {} for field in KIND_FIELDS.values()})
        for field, per_name in counts.items():
            slot = target.setdefault(field, {})
            for key, amount in per_name.items():
                slot[key] = slot.get(key, 0) + amount

    async def flush(self) -> int:
        """Write every pending (guild, day) and return how many were written.

        On the first failed write, that bucket and every one not yet written are kept for
        the next flush and the failure is logged with the exception type only. Never raises
        (a cancellation is re-raised after the counts are put back).
        """
        async with self._flush_lock:
            if not self._pending:
                return 0
            batch = list(self._pending.items())
            self._pending = {}
            written = 0
            try:
                for index, (bucket, counts) in enumerate(batch):
                    update = usage_update(bucket[1], counts)
                    if update is None:
                        continue
                    try:
                        await self._collection.update_one(
                            {"guild_id": bucket[0], "date": bucket[1]}, update, upsert=True)
                    except asyncio.CancelledError:
                        for kept_bucket, kept_counts in batch[index:]:
                            self._keep(kept_bucket, kept_counts)
                        raise
                    except Exception as exc:
                        for kept_bucket, kept_counts in batch[index:]:
                            self._keep(kept_bucket, kept_counts)
                        self.stats["failed_flushes"] += 1
                        logger.warning(
                            f"Usage flush failed ({type(exc).__name__}); "
                            f"{len(batch) - index} server-day(s) kept for the next flush"
                        )
                        return written
                    written += 1
            finally:
                # Counts what reached the database, also on a partial or cancelled flush.
                self.stats["flushed_buckets"] += written
            if len(self._pending) < self.max_pending_buckets:
                self._buckets_full_warned = False
            return written

    async def forget(self, guild_id: Any) -> int:
        """Drop every unwritten count of one server, all its days, and return how many
        server-days were dropped.

        For a caller about to delete the server's ``usage_daily`` rows: call this first, so
        no later flush can upsert a row back after the delete. It waits on the flush lock, so
        a flush in flight finishes before anything is dropped: a write it already made lands
        before the caller's delete, and counts a failed write put back (``_keep``) are dropped
        here instead of being sent again. Counts recorded for the server after this returns
        are kept as usual. Never raises (a cancellation is re-raised).
        """
        if guild_id is None:
            return 0
        gid = str(guild_id).strip()
        async with self._flush_lock:
            dropped = [bucket for bucket in self._pending if bucket[0] == gid]
            for bucket in dropped:
                del self._pending[bucket]
            if len(self._pending) < self.max_pending_buckets:
                self._buckets_full_warned = False
        return len(dropped)

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> None:
        """Start the background flush loop (idempotent). Needs a running event loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="usage_counter_flush")

    async def _run(self) -> None:
        # Waits on the stop event instead of sleeping, so close() ends the wait at once; a
        # flush that has started always runs to its end before the stop is seen.
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.flush_interval)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set():
                break
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - flush already contains its errors
                logger.warning(f"Usage flush loop error ({type(exc).__name__})")

    async def close(self, timeout: float = DEFAULT_CLOSE_TIMEOUT) -> int:
        """Stop the loop and flush what is left. Call before the database closes.

        A flush the loop has in flight is NOT cancelled: close() waits for it to finish, so a
        write the server already applied is never put back and sent twice. ``timeout`` bounds
        the whole call (that wait plus the final flush), so shutdown never hangs on a dead
        database: past it, the in-flight flush is cancelled (its counts are put back, see the
        module docstring, path 3) and a final flush still out of time is cancelled too, with
        its counts left unwritten. Returns how many server-days the final flush wrote.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        self._stop.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=max(0.0, deadline - loop.time()))
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                logger.warning("Usage flush still in flight at shutdown; it was cancelled")
            except Exception:  # pragma: no cover - the loop contains its own errors
                pass
        try:
            return await asyncio.wait_for(self.flush(), timeout=max(0.0, deadline - loop.time()))
        except asyncio.TimeoutError:
            logger.warning(
                f"Final usage flush ran out of time; {len(self._pending)} server-day(s) not written")
            return 0
