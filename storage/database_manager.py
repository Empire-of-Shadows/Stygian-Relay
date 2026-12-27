# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""DatabaseManagerBase - the generic, bot-agnostic Mongo manager.

This is the engine half of the database manager. It owns connection pooling, database
discovery, collection-manager construction, index creation, transactions, the shared
cache + change-stream coherency, health checks, and graceful shutdown.

It is ABSTRACT in practice: it does not know any bot's collections. Each bot supplies that
collection registry - a ``dict[str, CollectionConfig]`` - directly at construction (see
``Settings/storage/collections_reference.py``):

    # bot-owned - see Settings/storage/collections_reference.py
    db_manager = DatabaseManagerBase(
        primary_uri=bindings.MONGO_URIS["primary"],
        cache=bindings.build_cache(),
        watched_collections=bindings.WATCHED_COLLECTIONS,
        collection_configs=COLLECTIONS,
    )

Attribute-style accessors are auto-derived from the registry: every collection is reachable
as ``db_manager.<registry_key>``, and additionally as ``db_manager.<accessor>`` when a
``CollectionConfig.accessor`` alias is set - so there is no separate "database properties"
file. Both resolve through :meth:`get_collection_manager`.
"""

import os
import json
import time
import asyncio
import inspect
from pathlib import Path
from typing import Dict, List, Any, Callable, Optional
from datetime import datetime, timedelta, timezone

from pymongo import AsyncMongoClient, UpdateOne
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.asynchronous.collection import AsyncCollection
from dotenv import load_dotenv

from .core.collection_config import CollectionConfig
from .core.collection_manager import CollectionManager
from .core.connection_pool import ConnectionPool
from .cache.backend import CacheBackend
from .cache.local import LocalCache
from .cache.coherency import ChangeStreamWatcher
from .buffer.batch_writer import BatchWriter
from .error_text import describe_error, traceback_for
from .logging_compat import get_logger



def _bot_env_files(root: Path) -> List[Path]:
    """The env files of the bot at ``root`` that exist, in load order (the first file
    to set a variable wins): ``docker/.env.local``, then ``docker/.env``, or
    ``root/.env`` when there is no ``docker/.env``. The same rule as the runtime
    engine's ``utils/env.py`` ``project_env_files`` (the storage engine cannot import
    it: the engines are vendored independently). Never a file above ``root``."""
    docker = root / "docker"
    deploy = docker / ".env"
    files = [docker / ".env.local", deploy if deploy.is_file() else root / ".env"]
    return [path for path in files if path.is_file()]


def _load_bot_env() -> None:
    """Load the bot's own env files for anything that imports the engine before its
    entry point has (a script, a test). This file is vendored as
    ``<bot>/storage/database_manager.py``, so the bot root is two levels up. A bare
    ``load_dotenv()`` would walk up past the bot and load a parent folder's ``.env``
    (a different project's) on a development checkout. Variables already set always
    win, so in production (no env file, compose injects the values) nothing changes."""
    for path in _bot_env_files(Path(__file__).resolve().parents[1]):
        load_dotenv(path, override=False)


_load_bot_env()
logger = get_logger("DatabaseManager")

# Background database health probe (see ``DatabaseManagerBase.is_healthy``). The bot's /health
# endpoint answers from its own thread and must answer at once, so it cannot wait on MongoDB;
# a small task pings every pool on this cadence and ``is_healthy`` reads the last answer.
HEALTH_PING_INTERVAL_SECONDS = 20.0
HEALTH_PING_TIMEOUT_SECONDS = 3.0
# An answer older than this counts as a failure: the probe stopped reporting, which means the
# event loop is wedged or the task is gone - neither is a healthy service.
HEALTH_RESULT_MAX_AGE_SECONDS = 90.0


class DatabaseManagerBase:
    """MongoDB manager with pooling, CRUD, shared cache, coherency, and health checks.

    Construct with the bot's collection registry via ``collection_configs=`` (see
    ``Settings/storage/collections_reference.py``). Collections are exposed as
    ``db_manager.<key>`` / ``db_manager.<accessor>``.
    """

    def __init__(self, primary_uri: str = None, secondary_uri: str = None, *,
                 cache: Optional[CacheBackend] = None,
                 cache_defaults: Optional[Dict[str, Any]] = None,
                 watched_collections: Optional[List[str]] = None,
                 collection_configs: Optional[Dict[str, CollectionConfig]] = None,
                 **additional_uris):
        self.primary_uri = primary_uri or os.getenv("MONGO_URI")
        self.secondary_uri = secondary_uri
        self.additional_uris = additional_uris

        if not self.primary_uri:
            raise ValueError("Primary MongoDB URI not provided (set MONGO_URI env var)")

        self.connection_pools: Dict[str, ConnectionPool] = {}
        self.connection_pools['primary'] = ConnectionPool(self.primary_uri, connection_name='primary')

        if self.secondary_uri:
            self.connection_pools['secondary'] = ConnectionPool(self.secondary_uri, connection_name='secondary')
            logger.info("Secondary connection pool configured")

        for name, uri in self.additional_uris.items():
            if uri and name.endswith('_uri'):
                conn_name = name.removesuffix('_uri')
                self.connection_pools[conn_name] = ConnectionPool(uri, connection_name=conn_name)
                logger.info(f"{conn_name.capitalize()} connection pool configured")

        # One cache shared by every CollectionManager so the change-stream watcher can
        # invalidate across collections through a single backend. The backend the bot built
        # (``bindings.build_cache()``) is used as given, even when empty: ``is not None``,
        # never ``or``, because an empty LocalCache is falsy (it defines ``__len__``). Its
        # ``max_size`` is therefore the budget for ALL of the bot's collections together.
        self._cache: CacheBackend = (
            cache if cache is not None else LocalCache(**(cache_defaults or {}))
        )
        self._watched_keys: List[str] = list(watched_collections or [])
        self._watcher: Optional[ChangeStreamWatcher] = None
        # registry key -> callbacks run after a watched collection's cache namespace was
        # dropped (see ``add_change_listener``).
        self._change_listeners: Dict[str, List[Callable[[str, dict], Any]]] = {}
        self._batch_writer: Optional[BatchWriter] = None

        self.databases: Dict[str, AsyncDatabase] = {}
        self.collections: Dict[str, CollectionManager] = {}
        self._collection_configs: Dict[str, CollectionConfig] = {}
        self._initialized = False
        self._lock = asyncio.Lock()
        # Last answer from the background health probe, and when it was recorded
        # (time.monotonic). Only ever read through ``is_healthy``.
        self._health_ok = False
        self._health_checked_at = 0.0
        self._health_task: Optional[asyncio.Task] = None

        # Collection registry must be supplied directly at construction.
        if collection_configs is None:
            raise NotImplementedError(
                "DatabaseManagerBase requires collection_configs=... "
                "See Settings/storage/collections_reference.py."
            )
        self._collection_configs = dict(collection_configs)

        # Auto-derive attribute accessors (db_manager.<key> / db_manager.<accessor>).
        self._build_accessor_map()

    def _build_accessor_map(self) -> None:
        """Map attribute name -> registry key for ``db_manager.<name>`` access.

        Every collection is reachable by its registry key, and additionally by its optional
        ``CollectionConfig.accessor`` alias. Names that would shadow a real manager attribute
        or clash with another collection raise a clear error at construction time.
        """
        reserved = set(dir(self))  # real attributes/methods must not be shadowed
        accessors: Dict[str, str] = {}
        for key, config in self._collection_configs.items():
            for name in (key, getattr(config, "accessor", None)):
                if not name:
                    continue
                if name in reserved:
                    raise ValueError(
                        f"Collection accessor {name!r} collides with an existing "
                        f"DatabaseManager attribute; rename the registry key or accessor."
                    )
                if accessors.get(name, key) != key:
                    raise ValueError(
                        f"Collection accessor {name!r} is claimed by both "
                        f"{accessors[name]!r} and {key!r}; make it unique."
                    )
                accessors[name] = key
        self._accessor_map = accessors

    def __getattr__(self, name: str) -> "CollectionManager":
        """Resolve collection accessors to their managers.

        Only invoked when normal attribute lookup fails, so it never shadows real
        attributes/methods. Reads ``_accessor_map`` via ``__dict__`` to avoid recursion
        before it is set. Unknown names raise ``AttributeError``; known ones delegate to
        :meth:`get_collection_manager` (which raises ``RuntimeError`` before ``initialize()``).
        """
        if name.startswith("_"):
            raise AttributeError(name)
        accessor_map = self.__dict__.get("_accessor_map")
        if accessor_map and name in accessor_map:
            return self.get_collection_manager(accessor_map[name])
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    @property
    def cache(self) -> CacheBackend:
        """The shared cache backend (hit-first on reads)."""
        return self._cache

    @property
    def batch_writer(self) -> BatchWriter:
        """Shared write buffer for high-frequency counters (lazily started).

        Coalesces ``$inc``/``$set`` writes to the same document and flushes them through
        the collection managers on a size/interval trigger. Auto-flushed on ``close()``.
        Use only for deferrable, non-critical writes (see the buffer module docs)."""
        if self._batch_writer is None:
            self._batch_writer = BatchWriter(self.get_collection_manager)
            self._batch_writer.start()
        return self._batch_writer

    @property
    def is_connected(self) -> bool:
        """Check if the database manager is initialized and connected."""
        return self._initialized

    @property
    def is_healthy(self) -> bool:
        """Whether MongoDB answered the most recent health ping. Cheap, sync, any thread.

        This is what a /health endpoint should read (the vendored runtime ``health_endpoint``
        prefers it over ``is_connected``). ``is_connected`` only says ``initialize()`` once
        succeeded, so a database that dies after boot kept reporting healthy.

        The answer comes from the background probe that :meth:`initialize` starts: an
        ``admin ping`` on every connection pool every ``HEALTH_PING_INTERVAL_SECONDS``, each
        bounded by ``HEALTH_PING_TIMEOUT_SECONDS``. Never a collection scan or a count, unlike
        :meth:`health_check`. False before initialization, after :meth:`close`, when the last
        ping failed, and when the probe is running but its last answer is older than
        ``HEALTH_RESULT_MAX_AGE_SECONDS``. A manager initialized where no probe could start
        reports the last answer it recorded.
        """
        if not self._initialized or not self._health_ok:
            return False
        if (self._health_task is not None
                and time.monotonic() - self._health_checked_at > HEALTH_RESULT_MAX_AGE_SECONDS):
            return False
        return True

    def _record_health(self, ok: bool) -> None:
        self._health_ok = bool(ok)
        self._health_checked_at = time.monotonic()

    async def _ping_pools(self, timeout: float = HEALTH_PING_TIMEOUT_SECONDS) -> bool:
        """Ping every connection pool once. True only when every one answers in time.

        Reads each pool's existing client rather than ``pool.get_client()``, which runs its own
        health check and raises. Logs only the error type: the raw message can carry host or
        connection-string detail.
        """
        if not self.connection_pools:
            return False
        for name, pool in self.connection_pools.items():
            client = pool.client
            if client is None:
                return False
            try:
                await asyncio.wait_for(client.admin.command("ping"), timeout)
            except Exception as e:
                logger.debug(f"Health ping failed for connection {name}: {type(e).__name__}")
                return False
        return True

    async def _refresh_health(self) -> bool:
        """Run one probe and record the answer; logs only when the answer changes."""
        ok = await self._ping_pools()
        if ok != self._health_ok:
            if ok:
                logger.info("Database health probe: MongoDB is answering again.")
            else:
                logger.warning("Database health probe: MongoDB did not answer a ping.")
        self._record_health(ok)
        return ok

    async def _health_probe_loop(self) -> None:
        while True:
            await asyncio.sleep(HEALTH_PING_INTERVAL_SECONDS)
            try:
                await self._refresh_health()
            except Exception as e:  # the probe must outlive any single failure
                logger.warning(f"Database health probe error: {type(e).__name__}")
                self._record_health(False)

    def _start_health_probe(self) -> None:
        """Start the background probe on the running loop. A no-op without one."""
        if self._health_task is not None and not self._health_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("No running event loop; database health probe not started.")
            return
        self._health_task = loop.create_task(self._health_probe_loop(), name="db_health_probe")

    async def _stop_health_probe(self) -> None:
        task, self._health_task = self._health_task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"Database health probe ended with {type(e).__name__}")

    async def initialize(self):
        """Initialize the database manager with connection pooling and collection setup."""
        if self._initialized:
            return

        async with self._lock:
            if self._initialized:
                return

            try:
                logger.info("Initializing DatabaseManager...")

                for name, pool in self.connection_pools.items():
                    await pool.initialize()
                    logger.info(f"Initialized {name} connection pool")

                # Discover databases from all connections
                for connection_name, pool in self.connection_pools.items():
                    try:
                        client = await pool.get_client()
                        db_names = await client.list_database_names()
                        non_system_dbs = [db for db in db_names if db not in ['admin', 'local', 'config']]

                        logger.info(
                            f"Found {len(non_system_dbs)} databases in {connection_name} connection: {non_system_dbs}")

                        for db_name in non_system_dbs:
                            db_key = db_name
                            if connection_name != 'primary' and db_name in self.databases:
                                db_key = f"{connection_name}_{db_name}"
                                logger.debug(
                                    f"Database name conflict: {db_name} exists in multiple connections. Using {db_key}")

                            self.databases[db_key] = client[db_name]
                            logger.debug(f"Initialized database '{db_key}' from {connection_name} connection")

                    except Exception as e:
                        logger.warning(f"Error discovering databases from {connection_name} connection: {e}")
                        continue

                await self._initialize_collections()
                await self._create_all_indexes()
                await self._start_coherency()

                self._initialized = True
                # Every pool was pinged while initializing, so the first answer is known.
                self._record_health(True)
                self._start_health_probe()
                logger.info(f"DatabaseManager initialized successfully with {len(self.databases)} databases")

            except Exception as e:
                logger.error(f"Failed to initialize DatabaseManager: {e}")
                raise

    async def _initialize_collections(self):
        """Initialize collection managers (all sharing the one cache backend)."""
        for config_key, config in self._collection_configs.items():
            try:
                connection_name = config.connection
                if connection_name not in self.connection_pools:
                    logger.warning(
                        f"Connection '{connection_name}' not available for {config_key}, falling back to primary")
                    connection_name = 'primary'

                client = await self.connection_pools[connection_name].get_client()
                database = client[config.database]
                collection = database[config.name]

                if config.capped:
                    try:
                        await database.create_collection(
                            config.name,
                            capped=True,
                            size=config.max_size,
                            max=config.max_documents
                        )
                    except Exception:
                        pass  # Collection may already exist or capped creation unsupported

                manager = CollectionManager(collection, config, cache=self._cache)
                self.collections[config_key] = manager

                logger.debug(f"Initialized collection manager for {config_key} on {connection_name} connection")

            except Exception as e:
                logger.error(f"Error initializing collection {config_key}: {e}")
                raise

    async def _create_all_indexes(self):
        """Create indexes for all collections."""
        for config_key, manager in self.collections.items():
            try:
                await manager.create_indexes()
            except Exception as e:
                logger.warning(f"Error creating indexes for {config_key}: {describe_error(e)}")

    async def _start_coherency(self):
        """Attach change-stream coherency to the configured watched collections.

        ``watched_collections`` (the bot's ``bindings.WATCHED_COLLECTIONS``) holds REGISTRY
        KEYS, the keys of the bot's ``COLLECTIONS`` dict (e.g. ``"board_content"``), never
        bare MongoDB collection names. The watcher is keyed by that registry key end to end
        (stream, task name, cache namespace, ``on_change`` name), because a collection name
        alone is not unique: two databases can each hold a ``Content`` or ``Settings``.

        Degrades to TTL-only automatically when change streams are unavailable
        (e.g. standalone mongod): the watcher retries in the background and the bot runs
        on cache TTLs meanwhile. Never fatal: even a failure building the watcher is
        logged and the database manager starts without one."""
        if not self._watched_keys:
            return
        try:
            watch_map: Dict[str, AsyncCollection] = {}
            namespaces: Dict[str, str] = {}
            ignore_fields: Dict[str, tuple] = {}
            full_documents: Dict[str, Optional[str]] = {}
            for key in self._watched_keys:
                mgr = self.collections.get(key)
                if mgr is None:
                    logger.warning(f"watched_collections references unknown collection key {key!r}; skipping.")
                    continue
                watch_map[key] = mgr.collection
                namespaces[key] = mgr.cache_namespace
                ignored = tuple(mgr.config.watch_ignore_fields or ())
                if ignored:
                    ignore_fields[key] = ignored
                full_documents[key] = "updateLookup" if mgr.config.watch_full_document else None
            if not watch_map:
                return
            self._watcher = ChangeStreamWatcher(
                lambda n: watch_map[n], self._cache, list(watch_map),
                namespaces=namespaces, ignore_fields=ignore_fields,
                full_documents=full_documents,
                on_change=self._dispatch_change,
            )
            await self._watcher.start()
        except Exception as e:
            logger.warning(
                f"Change-stream coherency could not start ({type(e).__name__}: {e}); "
                f"cached data refreshes on its TTL only."
            )
            self._watcher = None

    def add_change_listener(self, key: str, callback: Callable[[str, dict], Any]) -> None:
        """Run ``callback(key, change)`` whenever the watched collection ``key`` changes.

        For caches the engine cannot see: a bot-side copy of the same documents (a typed
        config object, a member-preference cache, a setup gate) that would otherwise keep
        serving the old value after the engine cache was dropped. Called after the
        collection's cache namespace has been invalidated, for every change event and for
        a ``{"operationType": "resync"}`` after a stream came back from an outage (drop
        everything held from that collection). The callback may be sync or async; an
        exception is logged and swallowed, never reaching the watcher. An update event
        carries ``fullDocument`` only when the collection's config sets
        ``watch_full_document``; an update touching only its ``watch_ignore_fields`` never
        arrives.

        ``key`` is a registry key; an unknown key raises ``KeyError`` (a typo would
        otherwise never fire). A key that is not in ``WATCHED_COLLECTIONS``, or a bot
        with no live change stream, simply never calls back: the cache TTLs stay the
        freshness bound, as without a listener. Safe to call before ``initialize()``.
        """
        if key not in self._collection_configs:
            raise KeyError(f"add_change_listener: unknown collection key {key!r}")
        self._change_listeners.setdefault(key, []).append(callback)

    async def _dispatch_change(self, key: str, change: dict) -> None:
        """Hand one change of ``key`` to every listener registered for it."""
        for callback in list(self._change_listeners.get(key, ())):
            try:
                result = callback(key, change)
                if inspect.isawaitable(result):
                    await result
            except Exception as e:
                logger.error(f"Change listener for {key!r} failed: {describe_error(e)}", exc_info=traceback_for(e))

    def _ensure_initialized(self):
        """Ensure the database manager is initialized."""
        if not self._initialized:
            raise RuntimeError("DatabaseManager not initialized. Call initialize() first.")

    # Collection Access Methods

    def get_database(self, name: str) -> AsyncDatabase:
        """Get a database by name."""
        self._ensure_initialized()
        if name in self.databases:
            return self.databases[name]
        # Unknown name: resolve deterministically against the PRIMARY connection.
        # The old fallback returned ``client[name]`` from the first reachable pool,
        # which could silently hand back a same-named database on an unrelated
        # connection (e.g. when primary was momentarily down). Never cross pools.
        primary = self.connection_pools.get("primary")
        client = primary.client if primary is not None else None
        if client is None:
            raise ValueError(f"Database '{name}' not found and primary connection unavailable")
        self.databases[name] = client[name]
        return self.databases[name]

    def get_collection_manager(self, collection_key: str) -> CollectionManager:
        """Get a collection manager by key."""
        self._ensure_initialized()
        if collection_key not in self.collections:
            raise ValueError(f"Collection '{collection_key}' not configured")
        return self.collections[collection_key]

    def get_raw_collection(self, database_name: str, collection_name: str) -> AsyncCollection:
        """Get raw collection access for advanced operations."""
        database = self.get_database(database_name)
        return database[collection_name]

    def get_client(self, connection_name: str = 'primary') -> AsyncMongoClient:
        """Get a client for a specific connection."""
        self._ensure_initialized()
        if connection_name not in self.connection_pools:
            raise ValueError(f"Connection '{connection_name}' not configured")
        return self.connection_pools[connection_name].client

    async def get_client_async(self, connection_name: str = 'primary') -> AsyncMongoClient:
        """Get a client for a specific connection asynchronously."""
        self._ensure_initialized()
        if connection_name not in self.connection_pools:
            raise ValueError(f"Connection '{connection_name}' not configured")
        return await self.connection_pools[connection_name].get_client()

    # Transaction Support

    async def start_session(self, connection_name: str = 'primary', **kwargs):
        """Start a new database session for transactions."""
        self._ensure_initialized()
        client = await self.get_client_async(connection_name)
        return await client.start_session(**kwargs)

    async def with_transaction(self, callback: Callable, session_options: Dict = None,
                               connection_name: str = 'primary'):
        """Execute a callback within a transaction."""
        session_options = session_options or {}

        async with await self.start_session(connection_name, **session_options) as session:
            async with session.start_transaction():
                return await callback(session)

    # Utility Methods

    async def cleanup_old_data(self, collection_keys: List[str], days_to_keep: int = 90,
                               status: Optional[str] = None) -> Dict[str, Any]:
        """Delete documents older than ``days_to_keep`` (by ``created_at``) across the
        given collection keys. Optionally restrict to a ``status`` value. Generic: the
        caller chooses which collections to sweep (no hard-coded names)."""
        cutoff_date = datetime.now(tz=timezone.utc) - timedelta(days=days_to_keep)
        cleanup_results: Dict[str, Any] = {}

        for collection_key in collection_keys:
            if collection_key in self.collections:
                try:
                    manager = self.collections[collection_key]
                    query: Dict[str, Any] = {'created_at': {'$lt': cutoff_date}}
                    if status is not None:
                        query['status'] = status
                    deleted_count = await manager.delete_many(query)
                    cleanup_results[collection_key] = deleted_count
                    logger.info(f"Cleaned up {deleted_count} old records from {collection_key}")
                except Exception as e:
                    logger.error(f"Error cleaning up {collection_key}: {describe_error(e)}")
                    cleanup_results[collection_key] = f"Error: {describe_error(e)}"

        return cleanup_results

    async def export_mappings(self, file_path: Optional[str] = None) -> str:
        """Persist a JSON snapshot of discovered databases/collections and the configured
        collection registry. Diagnostic only (nothing reads it back) - it exists so operators
        can inspect what the manager mapped at startup. Defaults to
        ``Mappings/database_mappings.json`` relative to CWD; pass ``file_path`` to override."""
        self._ensure_initialized()
        target = Path(file_path) if file_path else Path("Mappings") / "database_mappings.json"
        target.parent.mkdir(parents=True, exist_ok=True)

        registry: Dict[str, Any] = {
            "exported_at": datetime.now(tz=timezone.utc).isoformat(),
            "connections": list(self.connection_pools.keys()),
            "databases": {},
            "collection_configs": {},
        }

        for db_name, database in self.databases.items():
            try:
                collection_names = await database.list_collection_names()
            except Exception as e:
                logger.warning(f"Could not list collections for {db_name}: {e}")
                collection_names = []
            registry["databases"][db_name] = sorted(collection_names)

        for key, cfg in self._collection_configs.items():
            registry["collection_configs"][key] = {
                "name": cfg.name,
                "database": cfg.database,
                "connection": cfg.connection,
                "index_count": len(cfg.indexes or []),
            }

        target.write_text(json.dumps(registry, indent=2, default=str), encoding="utf-8")
        logger.info(f"Exported database mappings to {target}")
        return str(target)

    async def health_check(self) -> Dict[str, Any]:
        """Perform comprehensive health check on all connections."""
        health_status = {
            'status': 'healthy',
            'timestamp': datetime.now(tz=timezone.utc).isoformat(),
            'connections': {},
            'collections': {},
            'cache': await self._cache.aget_stats(),
        }

        try:
            for name, pool in self.connection_pools.items():
                try:
                    client = await pool.get_client()
                    await client.admin.command('ping')
                    health_status['connections'][name] = 'healthy'
                except Exception as e:
                    # Expose only the error TYPE, never the raw message: it can carry
                    # host:port / connection-string detail that must not leak if a
                    # caller ever surfaces this on a public /health endpoint.
                    logger.warning(f"Health check failed for connection {name}: {e}")
                    health_status['connections'][name] = f'error: {type(e).__name__}'
                    health_status['status'] = 'degraded'

            for collection_key, manager in self.collections.items():
                try:
                    await manager.count_documents({})
                    health_status['collections'][collection_key] = 'healthy'
                except Exception as e:
                    logger.warning(f"Health check failed for collection {collection_key}: {describe_error(e)}")
                    health_status['collections'][collection_key] = f'error: {type(e).__name__}'
                    health_status['status'] = 'degraded'

        except Exception as e:
            logger.error(f"Health check aborted: {e}", exc_info=True)
            health_status['status'] = 'unhealthy'
            health_status['error'] = type(e).__name__

        return health_status

    async def close(self):
        """Close all database connections and cleanup resources."""
        try:
            logger.info("Closing DatabaseManager...")

            # Stop the health probe first so it never pings a pool that is being torn down,
            # and so is_healthy reads False from here on.
            await self._stop_health_probe()
            self._health_ok = False

            # Flush buffered writes BEFORE tearing down collections/pools so no queued
            # counter updates are lost on shutdown.
            if self._batch_writer is not None:
                await self._batch_writer.shutdown()
                self._batch_writer = None

            if self._watcher is not None:
                await self._watcher.stop()
                self._watcher = None

            await self._cache.aclear()
            self.collections.clear()
            self.databases.clear()

            for name, pool in self.connection_pools.items():
                await pool.close()
                logger.info(f"Closed {name} connection pool")

            self.connection_pools.clear()
            self._initialized = False
            logger.info("DatabaseManager closed successfully")

        except Exception as e:
            logger.error(f"Error closing DatabaseManager: {e}")


# Utility functions

async def ensure_unique_constraint(manager: CollectionManager,
                                   field: str,
                                   value: Any,
                                   exclude_id: Any = None) -> bool:
    """Ensure a field value is unique in the collection."""
    filter_dict = {field: value}
    if exclude_id:
        filter_dict['_id'] = {'$ne': exclude_id}

    existing = await manager.find_one(filter_dict)
    return existing is None


async def paginate_results(manager: CollectionManager,
                           filter_dict: Dict[str, Any] = None,
                           sort: List[tuple] = None,
                           page_size: int = 50,
                           page: int = 1) -> Dict[str, Any]:
    """Paginate query results."""
    filter_dict = filter_dict or {}
    skip = (page - 1) * page_size

    total_count, results = await asyncio.gather(
        manager.count_documents(filter_dict),
        manager.find_many(filter_dict, sort=sort, limit=page_size, skip=skip)
    )

    total_pages = (total_count + page_size - 1) // page_size

    return {
        'results': results,
        'pagination': {
            'current_page': page,
            'page_size': page_size,
            'total_items': total_count,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_prev': page > 1
        }
    }


async def batch_upsert(manager: CollectionManager,
                       documents: List[Dict[str, Any]],
                       match_fields: List[str]) -> Dict[str, int]:
    """Perform batch upsert operations based on matching fields."""
    if not documents or not match_fields:
        return {'inserted': 0, 'updated': 0}

    operations = []
    now = datetime.now(tz=timezone.utc)

    for doc in documents:
        filter_dict = {field: doc[field] for field in match_fields if field in doc}

        update_doc = doc.copy()
        update_doc['updated_at'] = now
        if 'created_at' not in update_doc:
            update_doc['created_at'] = now

        operation = UpdateOne(
            filter_dict,
            {'$set': update_doc},
            upsert=True
        )
        operations.append(operation)

    result = await manager.bulk_write(operations, ordered=False)

    return {
        'inserted': result['inserted_count'] + result.get('upserted_count', 0),
        'updated': result['modified_count']
    }
