"""storage_engine bindings - Stygian-Relay (bot-owned, NOT vendored).

The single integration point between the vendored storage engine and relay's environment.
The engine imports these names by name; everything else under ``storage/`` (except the
bot-owned ``collections.py`` - the consolidated registry + ``db_manager`` - and
``storage/bot_specific/relay/``) is vendored engine code - do not edit it here.

Template: ``EmpireSystems/storage_engine/bindings_reference.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from utils.env import load_project_env

# Relative imports so this resolves against the vendored ``storage`` package. The engine sits
# one level up now that the seam lives in storage/settings/.
from ..cache.backend import CacheBackend
from ..cache.local import LocalCache

# Relay's entrypoint (Relay.py) loads docker/.env (+ .env.local override) before use, but
# bindings is imported as soon as ``storage.manager`` is first touched - which can precede the
# entrypoint's own load (e.g. when a cog module is imported first). Load here too so the URI is
# always present. (Idempotent: load_dotenv() only fills unset keys unless override=True.)
# Three levels up: storage/settings/bindings.py -> settings -> storage -> the bot root.
_env_dir = Path(__file__).resolve().parent.parent.parent / "docker"
if (_env_dir / ".env").exists():
    load_dotenv(_env_dir / ".env")
else:
    # The bot's own fallback files only (a bare load_dotenv() walks up into parent folders).
    load_project_env()
load_dotenv(_env_dir / ".env.local", override=True)


# ── Connections (ENGINE CONTRACT: MONGO_URIS) ──────────────────────────────────
# Relay uses a single primary connection. NOTE: relay's env var is MONGO_URI (not MONGO_URI).
MONGO_URIS: Dict[str, Optional[str]] = {
    "primary": os.getenv("MONGO_URI"),
}


# ── Cache defaults (ENGINE CONTRACT: CACHE_DEFAULTS) ────────────────────────────
CACHE_DEFAULTS: Dict[str, Any] = {
    "max_size": 5000,
    "default_ttl": 300,
}


# ── Cache backend factory (ENGINE CONTRACT: build_cache) ────────────────────────
def build_cache() -> CacheBackend:
    """Return the cache backend this bot uses (in-process LocalCache)."""
    return LocalCache(**CACHE_DEFAULTS)


# ── Change-stream coherency (ENGINE CONTRACT: WATCHED_COLLECTIONS) ──────────────
# Registry keys of the collections the dashboard (its own process) writes and the bot reads
# through a cache, so a dashboard save reaches the running bot at once:
#   guild_settings    rules and server settings. GuildManager reads them through the engine
#                     GuildConfigStore, so the engine cache drop is all it takes. The
#                     forwarder's own lifetime_forwarded counter is excluded in collections.py
#                     (watch_ignore_fields), or every forwarded message would drop the cache.
#   user_preferences  members' privacy choices. Cached by the UserPreferenceCache in
#                     user_preferences.py, which the engine cannot see: its change listener
#                     there empties that cache.
# Not watched: premium_state / entitlements / bot_settings (written by the bot or the owner,
# never the dashboard; premium and limits stay on their 300 s cache) and the counters and
# logs (the bot's own constant writes). Change streams need a replica set. Without one (or
# without the changeStream privilege) the engine logs one warning, keeps retrying in the
# background, and these caches refresh on their TTLs (settings 60 s, privacy 60 s) as before.
WATCHED_COLLECTIONS: List[str] = ["guild_settings", "user_preferences"]


# ── Audit hook (ENGINE CONTRACT: audit_storage_event) - OPTIONAL ────────────────
async def audit_storage_event(
    *,
    collection: str,
    action: str,
    query: dict,
    actor_id: Optional[int] = None,
) -> None:
    """No-op: relay audits through ``storage/bot_specific/relay/audit.py``."""
    return None
