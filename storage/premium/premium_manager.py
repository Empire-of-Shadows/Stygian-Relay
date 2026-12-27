# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""PremiumManager - entitlement persistence + derived premium state.

Master-owned engine module, bot-agnostic and discord.py-free: it stores already-normalized
entitlement dicts (the cog converts ``discord.Entitlement`` -> dict and resolves the SKU -> tier
before calling in), so the same logic serves every bot. Reaches Mongo through the shared engine
``db_manager`` (``get_collection`` / ``db_client``); the application DB name is injected at
construction (``db_name``), so the manager carries no per-bot coupling.

Persists two collections in the injected DB:

- ``entitlements``   - one raw record per entitlement ``id`` (``_id == entitlement_id``), so
  every write is idempotent: event + reconcile + interaction for the same id converge.
- ``premium_state``  - one derived doc per scope (``_id == "{scope}:{scope_id}"``) that the
  hot read paths (is_premium / limits / dashboard / admin) consume instead of the raw records.

Reconcile health (last run, counts) is a subkey of the ``bot_settings`` global_config doc.

``deleted_at`` on an entitlement record is WHEN it was removed: stamped once, in the same
write that turns a record from live (``deleted`` false or absent) into ``deleted: True``,
whichever writer does it (an ENTITLEMENT_DELETE event, ``mark_deleted``, ``revoke_manual``,
the reconcile sweep, a reconcile or event payload that arrives deleted), and also on a
record first stored already deleted. Later writes to a deleted record (a duplicate or late
delete, a reconcile refresh) never move it, unlike ``last_updated_at``, which every write
re-stamps. It is removed when a record is written live again. Records removed before the
field existed simply lack it; it is never back-filled with a later time.

The one-shot legacy-subscription migration is opt-in: a bot that retired an older
code-redemption store passes ``legacy_subscriptions_collection`` and the manager folds those
still-active subscriptions into manual entitlements on ``initialize``; bots without such a
store leave it ``None`` and the step is skipped. It only ever creates the entitlement of a
subscription that has none, so a migrated grant the owner revoked stays revoked.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from pymongo import UpdateOne
from pymongo.errors import BulkWriteError

from ..error_text import describe_error, traceback_for
from ._time import ensure_utc
from .constants import (
    DISCORD_SOURCES,
    ENTITLEMENTS_COLLECTION,
    PREMIUM_STATE_COLLECTION,
    RECONCILE_HEALTH_KEY,
    SCOPE_GUILD,
    SCOPE_USER,
    SOURCE_MANUAL,
    SOURCE_RECONCILE,
    TIER_UNKNOWN,
)
from .state import PremiumState, compute_state

logger = logging.getLogger("PremiumManager")

# mark_deleted tries its two conditional writes again only when another writer flipped the
# record between them; each further round needs another such flip, so a handful is plenty.
_MARK_DELETED_ROUNDS = 5

# Canonical entitlement fields the manager mirrors from Discord (or a manual grant). Bookkeeping
# fields (first_seen_at / last_updated_at / deleted_at / fulfilled / consumed_at) are owned by
# the manager and are NOT overwritten from an incoming payload here.
_MIRRORED_FIELDS = (
    "sku_id",
    "application_id",
    "type",
    "deleted",
    "starts_at",
    "ends_at",
    "consumed",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state_id(scope: str, scope_id: str) -> str:
    return f"{scope}:{scope_id}"


class PremiumManager:
    """Owns the entitlements + premium_state collections and the reconcile safety net."""

    def __init__(
        self,
        database_core,
        *,
        db_name: str,
        on_state_change: Optional[Callable[[str, str], Any]] = None,
        tier_priority: Optional[List[str]] = None,
        legacy_subscriptions_collection: Optional[str] = None,
    ):
        self.db = database_core
        # Application DB the collections live in (injected so the manager is bot-agnostic).
        self._db_name = db_name
        # Fired after a scope's premium_state is recomputed, so e.g. GuildManager can drop its
        # premium cache. May be sync or async; both are handled.
        self.on_state_change = on_state_change
        # Highest-tier-first ordering for PremiumState.tier. The cog sets it from its SKU map.
        self.tier_priority = tier_priority or []
        # Opt-in: name of a retired code-redemption collection to fold into entitlements on
        # initialize(). None (default) skips the legacy migration entirely.
        self._legacy_subs_coll = legacy_subscriptions_collection

    # ── collection handles ────────────────────────────────────────────────────────

    def _entitlements(self):
        return self.db.get_collection(self._db_name, ENTITLEMENTS_COLLECTION)

    def _states(self):
        return self.db.get_collection(self._db_name, PREMIUM_STATE_COLLECTION)

    def _bot_settings(self):
        return self.db.get_collection(self._db_name, "bot_settings")

    # ── lifecycle ─────────────────────────────────────────────────────────────────

    async def initialize(self) -> None:
        """Ensure indexes and (when configured) run the one-shot legacy migration. Idempotent."""
        await self._ensure_indexes()
        if self._legacy_subs_coll:
            try:
                migrated = await self.migrate_legacy_subscriptions()
                if migrated:
                    logger.info(f"Migrated {migrated} legacy premium subscription(s) into entitlements")
            except Exception as e:
                logger.warning(f"Legacy premium-subscription migration failed (non-fatal): {describe_error(e)}", exc_info=traceback_for(e))

    async def _ensure_indexes(self) -> None:
        try:
            db = self.db.db_client[self._db_name]
            ent = db[ENTITLEMENTS_COLLECTION]
            # _id == entitlement_id already gives uniqueness; these back the read paths.
            await ent.create_index([("scope", 1), ("scope_id", 1), ("deleted", 1)])
            await ent.create_index("scope_id")
            await ent.create_index("sku_id")
            await ent.create_index("guild_id")
            await ent.create_index("user_id")
            await ent.create_index("source")

            state = db[PREMIUM_STATE_COLLECTION]
            await state.create_index([("scope", 1), ("is_premium", 1)])
            await state.create_index("scope_id")
            logger.info("✅ Premium indexes verified")
        except Exception as e:
            logger.warning(f"Failed to ensure premium indexes (non-fatal): {describe_error(e)}")

    # ── normalization ─────────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_scope(entitlement: Dict[str, Any]) -> tuple[str, str]:
        """Derive (scope, scope_id) from an incoming record.

        Explicit scope/scope_id win; otherwise guild_id -> guild, else user_id -> user.
        """
        scope = entitlement.get("scope")
        scope_id = entitlement.get("scope_id")
        if scope and scope_id:
            return scope, str(scope_id)
        gid = entitlement.get("guild_id")
        if gid:
            return SCOPE_GUILD, str(gid)
        uid = entitlement.get("user_id")
        if uid:
            return SCOPE_USER, str(uid)
        raise ValueError("entitlement has neither scope/scope_id nor guild_id/user_id")

    def _build_set(
        self,
        entitlement: Dict[str, Any],
        *,
        source: Optional[str],
        tier: Optional[str],
        now: datetime,
    ) -> Dict[str, Any]:
        scope, scope_id = self._resolve_scope(entitlement)
        set_fields: Dict[str, Any] = {
            "entitlement_id": str(entitlement["entitlement_id"]),
            "scope": scope,
            "scope_id": scope_id,
            "guild_id": str(entitlement["guild_id"]) if entitlement.get("guild_id") else (
                scope_id if scope == SCOPE_GUILD else None
            ),
            "user_id": str(entitlement["user_id"]) if entitlement.get("user_id") else (
                scope_id if scope == SCOPE_USER else None
            ),
            "tier": tier if tier is not None else (entitlement.get("tier") or TIER_UNKNOWN),
            "source": source if source is not None else entitlement.get("source"),
            "last_updated_at": now,
        }
        for key in _MIRRORED_FIELDS:
            if key in entitlement:
                value = entitlement[key]
                if key in ("starts_at", "ends_at"):
                    value = ensure_utc(value)
                set_fields[key] = value
        # Carry provenance / actor fields when present (manual grants, legacy migration).
        for extra in ("granted_by", "legacy_sub_id"):
            if entitlement.get(extra) is not None:
                set_fields[extra] = entitlement[extra]
        set_fields.setdefault("deleted", bool(entitlement.get("deleted", False)))
        set_fields.setdefault("consumed", bool(entitlement.get("consumed", False)))
        return set_fields

    @staticmethod
    def _upsert_writes(set_fields: Dict[str, Any], now: datetime) -> List[tuple]:
        """The writes, as ``(filter, update, upsert)``, that store one built record
        (``_build_set``) under its id.

        A live record is one upsert, which also clears ``deleted_at``. A deleted one is
        three writes, each deciding inside the database, that MUST run in the order given
        (``record_entitlement`` awaits them one by one, ``reconcile`` runs them as three
        bulk phases):

        1. insert the record if it does not exist yet, already deleted and stamped;
        2. turn a live record deleted, stamping ``deleted_at``;
        3. refresh a record that is already deleted, leaving its ``deleted_at`` alone.

        Inserting first is what makes a concurrent live write safe. After step 1 the record
        exists, so a live write for the same id that lands before step 2 is turned deleted
        (and stamped) by step 2, and one that lands after step 2 wins, which is right: it
        is the later write. In the reverse order (transition, refresh, insert) a live write
        that created the record between the first write and the last left it live with the
        delete lost. Run out of order, these writes are NOT safe."""
        eid = set_fields["entitlement_id"]
        if not set_fields.get("deleted"):
            return [(
                {"_id": eid},
                {"$set": set_fields, "$unset": {"deleted_at": ""},
                 "$setOnInsert": {"first_seen_at": now}},
                True,
            )]
        return [
            ({"_id": eid},
             {"$setOnInsert": {**set_fields, "first_seen_at": now, "deleted_at": now}}, True),
            ({"_id": eid, "deleted": {"$ne": True}},
             {"$set": {**set_fields, "deleted_at": now}}, False),
            ({"_id": eid, "deleted": True}, {"$set": set_fields}, False),
        ]

    # ── writes ────────────────────────────────────────────────────────────────────

    async def record_entitlement(
        self,
        entitlement: Dict[str, Any],
        *,
        source: Optional[str] = None,
        tier: Optional[str] = None,
        recompute: bool = True,
    ) -> Dict[str, Any]:
        """Idempotently upsert one entitlement (keyed by its id) and recompute the scope.

        ``entitlement`` must carry ``entitlement_id`` and enough to resolve a scope (either
        ``scope``+``scope_id`` or ``guild_id``/``user_id``). ``source``/``tier`` override the
        payload's own values. Returns the stored record. A payload with ``deleted: True``
        stamps ``deleted_at`` only if the record was live (see the module docstring).
        """
        now = _now()
        set_fields = self._build_set(entitlement, source=source, tier=tier, now=now)
        eid = set_fields["entitlement_id"]
        for query, update, upsert in self._upsert_writes(set_fields, now):
            await self._entitlements().update_one(query, update, upsert=upsert)
        stored = await self._entitlements().find_one({"_id": eid})
        if recompute:
            await self.recompute_state(set_fields["scope"], set_fields["scope_id"])
        return stored

    async def mark_deleted(self, entitlement_id: str) -> bool:
        """Mark a single entitlement deleted (refund/removal) and recompute its scope.

        Only the write that finds the record live stamps ``deleted_at``; marking an
        already-deleted record again leaves its removal time where it was. Both writes are
        conditional, so a live write landing between them cannot leave the record deleted
        without a removal time: the second write then finds nothing, and the pair is tried
        again against the record as it now is."""
        now = _now()
        eid = str(entitlement_id)
        doc = None
        for _ in range(_MARK_DELETED_ROUNDS):
            doc = await self._entitlements().find_one_and_update(
                {"_id": eid, "deleted": {"$ne": True}},
                {"$set": {"deleted": True, "last_updated_at": now, "deleted_at": now}},
            )
            if doc:
                break
            doc = await self._entitlements().find_one_and_update(
                {"_id": eid, "deleted": True},
                {"$set": {"last_updated_at": now}},
            )
            if doc or await self._entitlements().find_one({"_id": eid}, {"_id": 1}) is None:
                break
        else:
            logger.warning(
                "mark_deleted(%s): the record changed between every attempt to mark it; "
                "left as the other writers stored it.", eid,
            )
        if not doc:
            return False
        await self.recompute_state(doc["scope"], doc["scope_id"])
        return True

    async def mark_fulfilled(
        self, entitlement_id: str, *, consumed: bool = False, only_if_unfulfilled: bool = False
    ) -> bool:
        """Record that a one-time SKU was fulfilled (and optionally consumed). Idempotent.

        ``only_if_unfulfilled=True`` makes the write an atomic one-shot claim: it succeeds for
        exactly one caller and returns False for everyone else, so concurrent redeem flows
        (e.g. activating the same purchase for two different guilds) cannot double-spend.
        """
        now = _now()
        updates: Dict[str, Any] = {"fulfilled": True, "last_updated_at": now}
        if consumed:
            updates["consumed"] = True
            updates["consumed_at"] = now
        query: Dict[str, Any] = {"_id": str(entitlement_id)}
        if only_if_unfulfilled:
            query["fulfilled"] = {"$ne": True}
        doc = await self._entitlements().find_one_and_update(
            query,
            {"$set": updates},
        )
        if not doc:
            return False
        if consumed:
            await self.recompute_state(doc["scope"], doc["scope_id"])
        return True

    async def grant_manual(
        self,
        scope: str,
        scope_id: str,
        tier: str,
        *,
        duration_days: Optional[int] = None,
        sku_id: Optional[str] = None,
        actor_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Owner-granted premium that is not a real Discord entitlement.

        Bridges the gap until Discord monetization/SKUs are live (and covers comped grants).
        ``duration_days=None`` grants indefinitely (a lifetime-style grant).
        """
        now = _now()
        ends_at = now + timedelta(days=int(duration_days)) if duration_days else None
        record = {
            "entitlement_id": f"manual:{uuid.uuid4().hex}",
            "sku_id": sku_id or f"manual-{tier}",
            "application_id": None,
            "scope": scope,
            "scope_id": str(scope_id),
            "type": "manual",
            "tier": tier,
            "deleted": False,
            "starts_at": now,
            "ends_at": ends_at,
            "consumed": False,
            "source": SOURCE_MANUAL,
            "granted_by": str(actor_id) if actor_id else None,
        }
        return await self.record_entitlement(record, source=SOURCE_MANUAL, tier=tier)

    async def revoke_manual(self, scope: str, scope_id: str) -> int:
        """Delete a scope's manual grants (real Discord entitlements are left untouched)."""
        now = _now()
        res = await self._entitlements().update_many(
            {"scope": scope, "scope_id": str(scope_id), "source": SOURCE_MANUAL, "deleted": False},
            {"$set": {"deleted": True, "last_updated_at": now, "deleted_at": now}},
        )
        await self.recompute_state(scope, str(scope_id))
        return int(res.modified_count)

    # ── reconciliation (the missed-event safety net) ──────────────────────────────

    async def reconcile(
        self,
        records: List[Dict[str, Any]],
        *,
        sku_ids: Optional[List[str]] = None,
    ) -> Dict[str, int]:
        """Upsert everything a List-Entitlements pass returned, then mark-and-sweep the rest.

        ``records`` are normalized dicts (tier already resolved) from a SUCCESSFUL fetch. Any
        stored, non-deleted, Discord-sourced entitlement that is NOT in the fetched set is
        marked deleted so a missed ENTITLEMENT_DELETE still gets caught. ``sku_ids`` bounds the
        sweep to the SKUs actually queried. Manual grants are never swept.

        Guard: if the fetch returned nothing AND no sku bound is given, the sweep is skipped -
        a wipe on an empty/unbounded result is never correct (a failed fetch must not lapse
        everyone). Callers pass results only on success and never wipe on error.
        """
        now = _now()
        seen_ids: set[str] = set()
        affected: set[tuple[str, str]] = set()
        # One bulk phase per step of _upsert_writes: a record's writes must run in order, and
        # each phase holds at most one write per record, so a phase may run unordered.
        phases: List[List[UpdateOne]] = [[], [], []]

        for r in records:
            set_fields = self._build_set(r, source=SOURCE_RECONCILE, tier=r.get("tier"), now=now)
            eid = set_fields["entitlement_id"]
            seen_ids.add(eid)
            affected.add((set_fields["scope"], set_fields["scope_id"]))
            for step, (query, update, upsert) in enumerate(self._upsert_writes(set_fields, now)):
                phases[step].append(UpdateOne(query, update, upsert=upsert))

        added = updated = 0
        failed: Optional[BulkWriteError] = None
        for ops in phases:
            if not ops:
                continue
            try:
                result = await self._entitlements().bulk_write(ops, ordered=False)
            except BulkWriteError as exc:
                # Unordered: every other write in the phase was still attempted. The later
                # phases still run (each write is conditional, so a record whose earlier
                # write failed is left as it was), then the first failure is raised.
                failed = failed or exc
                continue
            added += int(result.upserted_count)
            updated += int(result.modified_count)
        if failed is not None:
            raise failed

        expired = 0
        if seen_ids or sku_ids:
            sweep_filter: Dict[str, Any] = {
                "deleted": False,
                "source": {"$in": list(DISCORD_SOURCES)},
                "_id": {"$nin": list(seen_ids)},
            }
            if sku_ids:
                sweep_filter["sku_id"] = {"$in": list(sku_ids)}
            # Note the scopes that are about to lose an entitlement so we recompute them too.
            async for d in self._entitlements().find(sweep_filter, {"scope": 1, "scope_id": 1}):
                affected.add((d.get("scope"), d.get("scope_id")))
            sweep = await self._entitlements().update_many(
                sweep_filter,
                {"$set": {"deleted": True, "last_updated_at": now, "swept_at": now,
                          "deleted_at": now}},
            )
            expired = int(sweep.modified_count)
        else:
            logger.warning(
                "Reconcile got an empty, unbounded result set - skipping mark-and-sweep to "
                "avoid wiping premium on a possibly-failed fetch."
            )

        for scope, scope_id in affected:
            if scope and scope_id:
                await self.recompute_state(scope, scope_id)

        summary = {"added": added, "updated": updated, "expired": expired, "seen": len(seen_ids)}
        await self._write_reconcile_health("ok", summary=summary)
        logger.info(
            f"Premium reconcile: +{added} new, {updated} updated, {expired} expired, "
            f"{len(seen_ids)} active"
        )
        return summary

    async def record_reconcile_error(self, message: str) -> None:
        """Note a failed reconcile in the health record without touching stored entitlements."""
        await self._write_reconcile_health("error", error=str(message)[:500])

    async def _write_reconcile_health(
        self, status: str, *, summary: Optional[Dict[str, int]] = None, error: Optional[str] = None
    ) -> None:
        payload: Dict[str, Any] = {"last_run_at": _now(), "last_status": status}
        if summary:
            payload.update(summary)
        if error:
            payload["error"] = error
        try:
            await self._bot_settings().update_one(
                {"_id": "global_config"},
                {"$set": {RECONCILE_HEALTH_KEY: payload}},
                upsert=True,
            )
        except Exception as e:
            logger.warning(f"Failed to write reconcile health (non-fatal): {describe_error(e)}")

    async def get_reconcile_health(self) -> Optional[Dict[str, Any]]:
        doc = await self._bot_settings().find_one({"_id": "global_config"}, {RECONCILE_HEALTH_KEY: 1})
        return (doc or {}).get(RECONCILE_HEALTH_KEY)

    # ── derived state ─────────────────────────────────────────────────────────────

    async def recompute_state(self, scope: str, scope_id: str) -> PremiumState:
        """Recompute and persist the derived premium_state doc for one scope."""
        scope_id = str(scope_id)
        records = [
            d async for d in self._entitlements().find({"scope": scope, "scope_id": scope_id})
        ]
        state = compute_state(scope, scope_id, records, tier_priority=self.tier_priority)
        await self._states().update_one(
            {"_id": _state_id(scope, scope_id)},
            {"$set": state.to_doc()},
            upsert=True,
        )
        await self._fire_state_change(scope, scope_id)
        return state

    async def _fire_state_change(self, scope: str, scope_id: str) -> None:
        if not self.on_state_change:
            return
        try:
            result = self.on_state_change(scope, scope_id)
            if hasattr(result, "__await__"):
                await result
        except Exception as e:
            logger.debug(f"on_state_change hook failed for {scope}:{scope_id}: {describe_error(e)}", exc_info=traceback_for(e))

    async def get_state(self, scope: str, scope_id: str) -> PremiumState:
        """Read the stored premium_state for a scope (free-tier default when absent)."""
        doc = await self._states().find_one({"_id": _state_id(scope, str(scope_id))})
        if not doc:
            return PremiumState(scope=scope, scope_id=str(scope_id))
        return PremiumState.from_doc(doc)

    async def is_premium(self, scope: str, scope_id: str) -> bool:
        """True if the scope is premium right now.

        Reads the derived doc but re-checks expiry so a time-limited grant that lapsed since
        the last recompute reports correctly (and is lazily recomputed) without waiting for
        the next reconcile pass.
        """
        state = await self.get_state(scope, str(scope_id))
        if not state.is_premium:
            return False
        if state.expires_at is not None and state.expires_at <= _now():
            # Lapsed since last recompute - refresh the doc, then report the fresh answer.
            fresh = await self.recompute_state(scope, str(scope_id))
            return fresh.is_premium
        return True

    async def get_tier(self, scope: str, scope_id: str) -> Optional[str]:
        state = await self.get_state(scope, str(scope_id))
        return state.tier if state.is_premium else None

    # Guild convenience wrappers (per-user callers pass SCOPE_USER explicitly).
    async def is_premium_guild(self, guild_id: str) -> bool:
        return await self.is_premium(SCOPE_GUILD, str(guild_id))

    async def get_guild_state(self, guild_id: str) -> PremiumState:
        return await self.get_state(SCOPE_GUILD, str(guild_id))

    # ── reads for admin / dashboard ───────────────────────────────────────────────

    async def list_entitlements(
        self,
        *,
        scope: Optional[str] = None,
        scope_id: Optional[str] = None,
        include_deleted: bool = False,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {}
        if scope:
            query["scope"] = scope
        if scope_id:
            query["scope_id"] = str(scope_id)
        if not include_deleted:
            query["deleted"] = False
        cursor = self._entitlements().find(query).sort("last_updated_at", -1)
        return await cursor.to_list(length=limit)

    async def list_premium_states(
        self, *, scope: str = SCOPE_GUILD, only_premium: bool = True, limit: int = 500
    ) -> List[PremiumState]:
        query: Dict[str, Any] = {"scope": scope}
        if only_premium:
            query["is_premium"] = True
        cursor = self._states().find(query).limit(limit)
        return [PremiumState.from_doc(d) async for d in cursor]

    # ── one-shot migration ────────────────────────────────────────────────────────

    async def migrate_legacy_subscriptions(self, *, default_tier: str = "premium") -> int:
        """Convert still-active legacy subscriptions into manual entitlements.

        Opt-in: only runs against the collection named by ``legacy_subscriptions_collection`` at
        construction (returns 0 when unset). Retiring an older code-redemption system must not
        drop premium a guild already paid for. Deterministic id (``legacy:<sub _id>``) makes this
        idempotent; the source subscription docs are preserved, not deleted.

        It runs on every start, so it only ever CREATES: a subscription whose entitlement
        already exists is left exactly as stored. An owner who revoked a migrated grant
        (``revoke_manual``) keeps it revoked across restarts, and a subscription that turns
        up later is still migrated on the next start.
        """
        if not self._legacy_subs_coll:
            return 0
        now = _now()
        subs = self.db.get_collection(self._db_name, self._legacy_subs_coll)
        ent = self._entitlements()
        migrated = 0
        async for sub in subs.find({"is_active": True}):
            is_lifetime = bool(sub.get("is_lifetime"))
            expires_at = ensure_utc(sub.get("expires_at"))
            if not is_lifetime and (expires_at is None or expires_at <= now):
                continue  # already lapsed - nothing to carry over
            gid = sub.get("guild_id")
            if not gid:
                continue
            gid = str(gid)
            eid = f"legacy:{sub.get('_id')}"
            set_fields = {
                "entitlement_id": eid,
                "sku_id": "legacy-migration",
                "application_id": None,
                "scope": SCOPE_GUILD,
                "scope_id": gid,
                "guild_id": gid,
                "user_id": None,
                "type": "manual",
                "tier": default_tier,
                "deleted": False,
                "starts_at": ensure_utc(sub.get("activated_at")) or now,
                "ends_at": None if is_lifetime else expires_at,
                "consumed": False,
                "source": SOURCE_MANUAL,
                "legacy_sub_id": str(sub.get("_id")),
                "last_updated_at": now,
            }
            # Insert-only: every field goes in $setOnInsert, so an existing record (live,
            # revoked or swept) is matched and left untouched.
            result = await ent.update_one(
                {"_id": eid},
                {"$setOnInsert": {**set_fields, "first_seen_at": now}},
                upsert=True,
            )
            if result.upserted_id is not None:
                migrated += 1
            await self.recompute_state(SCOPE_GUILD, gid)
        return migrated
