"""storage_engine - collection registry + manager for Stygian-Relay (bot-owned, NOT vendored).

This one file declares relay's collections AND constructs the shared ``db_manager`` the rest of
the bot imports (``from storage.settings.collections import db_manager``). It replaces the old
``define_collections`` + ``manager`` pair: the engine base builds its own per-collection accessor
map (``db_manager.<registry_key>``) from the registry at construction, so no ``DefineCollections``
mixin (or ``database_properties.py``) is needed.

All collections live in the single ``discord_forwarding_bot`` database (name preserved so
existing data is reused - no migration). Indexes are intentionally omitted for the historical
collections: their index shapes are created by ``GuildManager.initialize_default_settings()`` /
``_ensure_indexes()`` (the historical source of truth, including the TTL indexes), and
re-declaring them here would risk duplicate-name conflicts. Registering the collections still
gives the engine awareness + access. ``user_preferences`` is the exception - it is new, no
GuildManager routine touches it, so it declares its own index below and the engine builds it -
and so are the indexes the premium-lapse check and its sweep need (one on ``audit_logs``,
and two each on ``guild_settings``, ``premium_state`` and ``entitlements``): none of
GuildManager's or PremiumManager's own indexes serves them, and their key shapes differ, so
nothing conflicts.

Relay's domain layer (``storage/bot_specific/relay/{guild,audit}``) was carried over from the
retired bespoke ``database/`` package and expresses its queries against a motor-style collection
handle. The two thin back-compat accessors on ``DatabaseManager`` let that proven logic run
unchanged on the engine's pymongo connection: ``get_collection`` aliases ``get_raw_collection``,
and ``db_client`` exposes the primary ``AsyncMongoClient`` (the engine owns the pool).

ENGINE CONTRACT: the registry is a ``dict[str, CollectionConfig]`` passed as
``collection_configs=``. The dict key is the *registry key* passed to
``db_manager.get_collection_manager(key)`` and listed in ``bindings.WATCHED_COLLECTIONS``.

Template: ``EmpireSystems/Settings/storage/collections_reference.py``.
"""

from __future__ import annotations

from pymongo import AsyncMongoClient, IndexModel
from pymongo.asynchronous.collection import AsyncCollection

from storage.core.collection_config import CollectionConfig
from storage.database_manager import DatabaseManagerBase
from . import bindings

# Relay's single application database (preserved name - data reused, no migration).
RELAY_DB = "discord_forwarding_bot"

# Collections owned by relay's domain layer (storage/bot_specific/relay/guild/guild_manager.py).
# Mirrors database/constants.REQUIRED_COLLECTIONS.
_RELAY_COLLECTIONS = [
    "guild_settings",
    "message_logs",
    "error_logs",
    "rate_limits",
    "bot_settings",
    "user_permissions",
    # Entitlement-backed premium: raw `entitlements` records fold into the derived
    # `premium_state` doc per scope (indexes owned by PremiumManager._ensure_indexes).
    "entitlements",
    "premium_state",
    # Retired code-redemption store. Kept registered so the one-shot legacy migration can
    # read it; no new writes. `premium_codes` is dropped - codes are no longer issued.
    "premium_subscriptions",
    "audit_logs",
    "runtime_state",
    "daily_counters",
    "setup_sessions",
]

# Per-member privacy choices (the dashboard's /me/privacy page and the two forwarding
# gates in commands/forward/forward.py). Unlike every collection above, no GuildManager
# routine creates its index, so this one IS declared here - the engine builds it on
# startup. One document per user: the account-wide choices, plus ``guilds.<guild id>`` for
# choices made for one server only.
USER_PREFERENCES = "user_preferences"

# registry_key -> CollectionConfig. Relay's registry keys and Mongo collection names are
# identical, so the auto-derived accessors reproduce the old typed access byte-for-byte.
COLLECTIONS: dict[str, CollectionConfig] = {
    name: CollectionConfig(name=name, database=RELAY_DB, connection="primary", indexes=[])
    for name in _RELAY_COLLECTIONS
}

# guild_settings is watched (bindings.WATCHED_COLLECTIONS), and the forwarder bumps each
# server's all-time ``lifetime_forwarded`` counter in it after every forwarded message. That
# counter is the bot's own hot write, not a settings change, so it must not drop the
# settings cache on every message (GuildManager.log_forwarded_messages).
COLLECTIONS["guild_settings"].watch_ignore_fields = ("lifetime_forwarded",)

# The premium-lapse check reads one server's "Premium has ended" change-history entry
# (GuildManager.check_premium_lapse: guild_id + action "premium_lapse_grace", ended at or
# after the current premium episode's start, earliest first, one document). No
# GuildManager routine creates an index for it (its audit_logs indexes are guild_id +
# created_at and the TTL), so it is declared here and the engine builds it on startup
# (DatabaseManagerBase._create_all_indexes -> createIndexes, an online build that does not
# block the live collection's reads or writes; a failure is logged and never stops the
# bot). Partial on the action, so it only holds those entries and stays tiny.
COLLECTIONS["audit_logs"].indexes = [
    IndexModel(
        [("guild_id", 1), ("payload.ended_at", 1)],
        name="premium_lapse_history",
        partialFilterExpression={"action": "premium_lapse_grace"},
    ),
]

# The premium-lapse sweep (GuildManager.find_premium_lapse_candidates) runs every 30 minutes
# and must cost what CHANGED, not how many servers there are. Its reads, all range or
# equality reads on these indexes (built by the engine on startup like the one above; their
# key shapes differ from GuildManager's and PremiumManager's own indexes, so nothing
# conflicts):
# - servers with a lapse record: partial on premium_lapse.first_seen_at, so it holds only
#   servers that ever lapsed (a handful), keyed by settled_at for the open ones;
# - premium_state docs the engine rewrote since the previous sweep (scope + updated_at);
# - grants that ran out since then (scope + expires_at);
# - entitlement records that ran out (scope + ends_at) or were removed or used up
#   (scope + last_updated_at) since then, for a state a failed recompute left stale;
# - servers that (re)joined since then (guild_settings created_at), since kicking the bot
#   deletes a server's lapse record.
COLLECTIONS["guild_settings"].indexes = [
    IndexModel(
        [("premium_lapse.settled_at", 1)],
        name="premium_lapse_open",
        partialFilterExpression={"premium_lapse.first_seen_at": {"$exists": True}},
    ),
    IndexModel([("created_at", 1)], name="relay_settings_created"),
]
COLLECTIONS["premium_state"].indexes = [
    IndexModel([("scope", 1), ("updated_at", 1)], name="relay_premium_changed"),
    IndexModel([("scope", 1), ("expires_at", 1)], name="relay_premium_expiry"),
]
COLLECTIONS["entitlements"].indexes = [
    IndexModel([("scope", 1), ("ends_at", 1)], name="relay_entitlement_ends"),
    IndexModel([("scope", 1), ("last_updated_at", 1)], name="relay_entitlement_changed"),
]

COLLECTIONS[USER_PREFERENCES] = CollectionConfig(
    name=USER_PREFERENCES,
    database=RELAY_DB,
    connection="primary",
    # user_id is stored as a STRING, like every other id in this database. The lookup is
    # on the hot forwarding path (once per author per cache TTL), so it is indexed, and
    # unique because a second document for the same member would make the answer depend
    # on which one Mongo returned first.
    indexes=[IndexModel([("user_id", 1)], unique=True, name="user_id_unique")],
)

# How often each command and component is used, per server per UTC day (the engine
# ``storage.usage.UsageCounter``, fed by ``commands/common/usage_tracking.py``; read by the
# dashboard for fleet staff). One document per (guild_id, date): ``total`` plus
# ``commands`` / ``components`` count maps. Never records who used anything.
# ``guild_id`` is a STRING. TTL: a day's document is removed 400 days after that day
# (``expires_at``, set on insert).
COLLECTIONS["usage_daily"] = CollectionConfig(
    name="UsageDaily",
    database=RELAY_DB,
    connection="primary",
    indexes=[
        IndexModel([("guild_id", 1), ("date", 1)], unique=True, name="usage_guild_date_uq"),
        IndexModel([("date", 1)], name="usage_date_idx"),
        IndexModel([("expires_at", 1)], name="usage_ttl", expireAfterSeconds=0),
    ],
)

# The bot's own list of the servers it is in (the engine ``storage.usage.GuildDirectory``,
# kept by ``commands/common/usage_tracking.py``): name, icon hash, member count, present/left.
# Lets the dashboard show the server and member totals without asking Discord. ``guild_id``
# is a STRING like ``usage_daily``.
COLLECTIONS["guild_directory"] = CollectionConfig(
    name="GuildDirectory",
    database=RELAY_DB,
    connection="primary",
    indexes=[
        IndexModel([("guild_id", 1)], unique=True, name="guild_directory_guild_id_uq"),
        IndexModel([("present", 1)], name="guild_directory_present_idx"),
    ],
)

# Servers whose data is due to be deleted (``storage/settings/pending_purges.py``, swept by
# ``commands/common/guild_purge.py``): one document per server, ``{guild_id (STRING),
# purge_at, detected_at (int Unix seconds), reason}``. Written for a server the bot is not in
# but still holds data for (removed while the bot was offline, or left over from an earlier
# removal; due 48 hours after it was found), and for a live removal whose immediate delete
# did not finish (due at once, for the retry). It is the promise to delete, so it has NO TTL,
# and it is removed last, only once every delete step has succeeded, or when the bot is back
# in the server.
COLLECTIONS["pending_guild_purges"] = CollectionConfig(
    name="PendingGuildPurges",
    database=RELAY_DB,
    connection="primary",
    indexes=[
        IndexModel([("guild_id", 1)], unique=True, name="pending_purge_guild_uq"),
        IndexModel([("purge_at", 1)], name="pending_purge_due_idx"),
    ],
)

# What commands/common/profile_art.py last applied as the bot's own avatar and banner
# (2026-12-17): one document per Discord application, so a restart does not upload the same
# pictures again. Holds no server and no member data, so no purge step touches it.
COLLECTIONS["profile_art"] = CollectionConfig(
    name="ProfileArt",
    database=RELAY_DB,
    connection="primary",
    indexes=[
        IndexModel([("application_id", 1)], unique=True, name="profile_art_application_id_uq"),
    ],
)

# Open permission failures (2026-12-29; the engine ``PermissionIncidents``, the bot's one store
# is ``storage/settings/incidents.py``): a copy, a source channel read or a log channel notice
# Discord refused, shown on the admin panel and the dashboard. One record per server and
# feature, and per rule for the two forwarding features. ``guild_id`` (STRING) is the server
# that owns the rule; ``failed_in`` the other server, when the failure was there. Names a
# permission, a channel and a server, never a member. No TTL: a record goes when it works
# again, when the rule or channel changes, or with either server's data. New, no migration.
COLLECTIONS["permission_incidents"] = CollectionConfig(
    name="PermissionIncidents",
    database=RELAY_DB,
    connection="primary",
    indexes=[
        IndexModel([("guild_id", 1)], name="incident_guild_id_idx"),
        # Only cross-server failures carry the field; read when the bot leaves that server.
        IndexModel([("failed_in", 1)], name="incident_failed_in_idx", sparse=True),
    ],
)


class DatabaseManager(DatabaseManagerBase):
    """Relay's MongoDB manager: engine core + compat seam for the motor-era domain layer."""

    def get_collection(self, database_name: str, collection_name: str) -> AsyncCollection:
        """Back-compat alias for the engine's ``get_raw_collection`` (motor-era API)."""
        return self.get_raw_collection(database_name, collection_name)

    @property
    def db_client(self) -> AsyncMongoClient:
        """Back-compat: the primary pymongo client (the engine owns the connection pool)."""
        return self.get_client()


# Global database manager instance (shared across the bot; initialized at startup in Relay.py).
db_manager = DatabaseManager(
    primary_uri=bindings.MONGO_URIS["primary"],
    cache=bindings.build_cache(),
    watched_collections=bindings.WATCHED_COLLECTIONS,
    collection_configs=COLLECTIONS,
)
