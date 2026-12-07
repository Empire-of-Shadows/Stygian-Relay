# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""storage_engine.usage - feature usage counts and the server directory, for bot dashboards.

Opt-in: nothing here runs until a bot wires it. A bot registers two collections in its seam
(``usage_daily`` and ``guild_directory``), constructs ``UsageCounter`` and ``GuildDirectory``
over their ``CollectionManager``s, and feeds them from its own listeners:

- ``UsageCounter.record(guild_id, "command", command_usage_name(command))`` on a completed
  slash command or context menu;
- ``UsageCounter.record(guild_id, "component", component_usage_name(custom_id, RULES))`` on
  a button, select or modal submit, where ``RULES`` is the bot's own map of id prefix to the
  number of leading ``:`` segments that form a stable name (an id no rule matches is not
  counted);
- ``GuildDirectory.sync`` once ready, ``upsert`` / ``mark_left`` on join / update / leave,
  ``set_member_counts`` from a periodic refresh.

Counts are per server per UTC day and never record who did anything. Imports nothing
bot-specific and no discord.py.
"""

from .counter import (
    DEFAULT_CLOSE_TIMEOUT,
    DEFAULT_FLUSH_INTERVAL,
    KIND_COMMAND,
    KIND_COMPONENT,
    KIND_FEATURE,
    KIND_FIELDS,
    MAX_NAMES_PER_KIND,
    MAX_PENDING_BUCKETS,
    RETENTION_DAYS,
    UsageCounter,
    expires_at_for,
    usage_update,
    utc_day,
)
from .directory import MAX_NAME_LENGTH, GuildDirectory, guild_member_count
from .naming import (
    MAX_KEY_LENGTH,
    command_usage_name,
    component_usage_name,
    feature_usage_name,
    safe_key,
    split_feature_key,
)

__all__ = [
    "UsageCounter",
    "GuildDirectory",
    "command_usage_name",
    "component_usage_name",
    "feature_usage_name",
    "split_feature_key",
    "safe_key",
    "usage_update",
    "utc_day",
    "expires_at_for",
    "guild_member_count",
    "KIND_COMMAND",
    "KIND_COMPONENT",
    "KIND_FEATURE",
    "KIND_FIELDS",
    "DEFAULT_FLUSH_INTERVAL",
    "DEFAULT_CLOSE_TIMEOUT",
    "MAX_NAMES_PER_KIND",
    "MAX_PENDING_BUCKETS",
    "RETENTION_DAYS",
    "MAX_KEY_LENGTH",
    "MAX_NAME_LENGTH",
]
