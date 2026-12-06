# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
from dataclasses import dataclass
from typing import List, Optional, Tuple

from pymongo import IndexModel


@dataclass
class CollectionConfig:
    """Configuration for a collection including indexes and settings.

    A bot declares one of these per collection in its collection registry
    (see ``Settings/storage/collections_reference.py``). The engine uses ``connection`` to pick a
    pool, ``database``/``name`` to resolve the collection, ``indexes`` to build indexes on
    startup, and the capped-collection fields when ``capped`` is set.

    ``accessor`` is an optional short attribute name: when set, the manager exposes this
    collection as ``db_manager.<accessor>`` (e.g. ``accessor="guild_config"`` →
    ``db_manager.guild_config``). Collections are always reachable by their registry key too,
    so this is pure sugar - omit it to access by key.

    ``watch_ignore_fields`` only matters when the collection is watched (its key is in
    ``bindings.WATCHED_COLLECTIONS``). It names the fields the BOT ITSELF writes constantly
    (a counter bumped on every message, a last-seen stamp). An update that changes nothing
    but these fields (or paths under them) is not a settings change: the watcher drops no
    cache entry and calls no change listener for it, so the bot's own hot writes cannot
    turn the watcher into an invalidation storm. An update that also touches any other
    field is handled as usual. Never list a field the dashboard edits. The server filters
    these updates out, so they do not even reach the bot.

    ``watch_full_document`` also only matters when the collection is watched. Set it when a
    change listener of this collection reads ``change["fullDocument"]`` on an update: the
    server then looks up the whole current document for every update event. Off (the
    default), an update event carries only ``documentKey`` and what changed, and costs the
    server no extra read; inserts and replaces carry the full document either way.
    """
    name: str
    database: str
    connection: str = 'primary'
    indexes: List[IndexModel] = None
    accessor: Optional[str] = None
    capped: bool = False
    max_size: int = None
    max_documents: int = None
    watch_ignore_fields: Tuple[str, ...] = ()
    watch_full_document: bool = False
