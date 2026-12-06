# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
# Global database mapping storage
# This dictionary stores the database name for each bot instance.
DATABASE_MAPPINGS = {}

# This dictionary stores the collection name for each data type.
COLLECTION_REGISTRY = {}

# Required collections for the Discord Forwarding Bot
# These collections are essential for the bot's operation and will be created if they don't exist.
REQUIRED_COLLECTIONS = {
    'guild_settings',
    'message_logs',
    'error_logs',
    'rate_limits',
    'bot_settings',
    'user_permissions',
    # Entitlement-backed premium (per-guild now, per-user ready). `entitlements` holds one
    # record per Discord entitlement id (plus manual grants); `premium_state` is the derived
    # fast-read doc per scope. `premium_subscriptions` is the retired code-redemption store,
    # read once by the legacy migration and otherwise dormant.
    'entitlements',
    'premium_state',
    'premium_subscriptions',
    'audit_logs',
    'runtime_state',
    # Atomic per-(guild, day) forwarded counters; TTL'd 3 days after the
    # day they cover. See guild_manager._ensure_indexes.
    'daily_counters',
    # Wizard setup-session persistence; TTL on expires_at handles eviction.
    'setup_sessions',
}

# Default bot settings
# These settings are used to configure the bot's global behavior.
DEFAULT_BOT_SETTINGS = {
    "_id": "global_config",
    "max_rules_per_guild": 15,
    "max_rules_premium": 40,
    "rate_limit_per_channel": 50,
    "maintenance_mode": False,
    "premium_enabled": True,
    "free_tier_daily_limit": 500,
    "premium_tier_daily_limit": 5000,
    "auto_setup_new_guilds": True,
    "welcome_message_enabled": True,
    # Forwarding throughput cap per guild (token bucket).
    "forward_rate_per_second": 10,
    # Default validity (days) for unredeemed premium codes.
    "code_default_validity_days": 90,
    # Idle timeout for setup wizard sessions (minutes).
    "session_ttl_minutes": 30,
    # Cooldown between branding insertions per guild (minutes).
    "branding_cooldown_minutes": 10
}

# When a server's premium ends, every premium feature keeps working for this many days
# (owner ruling 2026-12-04, kept 2026-12-05). After that the premium part simply stops
# running: nothing stored is switched off or rewritten, and it all works again the moment
# premium returns. The dashboard keeps its own copy (dashboard/services/premium.py
# PREMIUM_LAPSE_GRACE_DAYS), which must match.
PREMIUM_LAPSE_GRACE_DAYS = 3
# The grace is counted from when premium actually ended (the entitlement's own end, or when
# it was removed), so it cannot restart; see guild_manager.premium_reading_from.
PREMIUM_LAPSE_GRACE_SECONDS = PREMIUM_LAPSE_GRACE_DAYS * 24 * 3600

# After a premium or plan-limit read fails, the last known value (or, with none, the
# fail-open "unknown" reading) is reused for this long before the database is tried again,
# so an outage costs one slow read per guild per interval, not one per message.
PREMIUM_READ_RETRY_SECONDS = 45

# The "Premium has ended" log-channel notice: a send that fails for a passing reason (a
# Discord 5xx, a timeout, a rate limit) is tried again on this many sweeps at most (one
# sweep every 30 minutes), then given up. A missing channel or one the bot may not post in
# is never retried. The change-history entry is written either way.
PREMIUM_LAPSE_NOTICE_ATTEMPTS = 6

# A process that claimed the writing of a lapse's change-history entry and then died holds
# the claim this long before another sweep may take it over.
PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS = 600

# The premium-lapse sweep only looks at servers whose premium_state changed (or whose
# grant ran out) since its previous run, read from the mark it keeps in bot_settings
# (_id PREMIUM_SWEEP_MARK_ID). Each run looks back this much further than where the
# previous one started, so a write in flight or a clock a little behind is never missed.
PREMIUM_SWEEP_MARK_ID = "premium_lapse_sweep"
PREMIUM_SWEEP_OVERLAP_SECONDS = 300

# Default guild settings template
# This template is used to create the settings for a new guild.
DEFAULT_GUILD_SETTINGS_TEMPLATE = {
    "master_log_channel_id": None,
    "manager_role_id": None,
    "is_enabled": True,
    "premium_tier": "free",
    "auto_setup_complete": True,
    "features": {
        "forwarding_enabled": True,
        "logging_enabled": False,
        "auto_cleanup": True,
        "notify_on_error": True
    },
    "limits": {
        "max_rules": 3,
        "daily_messages": 100,
        "rule_creation_enabled": True
    },
    "rules": [
    ],
    # Source guild IDs allowed to forward INTO this guild via cross-guild
    # rules. Empty list = block all cross-guild inbound forwards. Same-guild
    # rules are unaffected. Stored as ints.
    "inbound_allowed_guilds": []
}
