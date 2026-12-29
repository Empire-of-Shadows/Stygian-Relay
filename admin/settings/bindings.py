"""Stygian-Relay - admin engine bindings (the per-bot seam).

The vendored engine (``admin_cog.py``) is byte-identical across every bot; it reaches all of
Stygian-Relay's backends through the names defined here. See
``admin_engine/bindings_reference.py`` for the full contract.

All persistence flows through the vendored storage engine: per-guild settings via
``guild_manager`` (which owns the ``guild_settings`` collection + its cache) and audit entries
via ``audit_log``. The panel binds its leaves to inline ``guild_manager`` accessors in
``panel_configs.py``, so the generic ``config_*`` doers here are for engine-contract
completeness; Relay's panel has no collection-reset/delete actions, so the ``db_*`` doers are
inert stubs (the same pattern as TheHost).

Relay has no ``panel_branding.py``/``role_auth.py``; the static branding text and the tier
resolver the engine reads are defined inline below (as in the reference template).
"""

from __future__ import annotations

from typing import Any

import discord

from commands.help.help_content import SUPPORT_INVITE_URL as _SUPPORT_INVITE_URL
from storage.bot_specific.relay import guild_manager, audit_log

import logging

logger = logging.getLogger("AdminBindings")


# ── Static configuration the engine reads ───────────────────────────────────────

BOT_NAME = "Stygian-Relay"

# This bot's support-server invite (defined once in commands/help/help_content.py).
# With it set, the engine ends every panel crash notice with "If this keeps
# happening, report it in the [support server](<url>)." and gives panel views and
# modals a support-aware on_error. Expected refusals never carry it.
SUPPORT_INVITE_URL: str = _SUPPORT_INVITE_URL

# The Relay panel is admin-only. resolve_panel_role below returns exactly
# "admin" or "none". The engine's mod machinery (`PanelNode.mod_allowed`, the
# `MOD_ALLOWED_CATEGORIES` fallback binding, `auth.effective_mod_allowed`) was
# REMOVED fleet-wide on 2026-08-06 - those names no longer exist anywhere, so do
# not go looking for them.

SETUP_GUIDE_TEXT = (
    "**Getting started with Stygian-Relay**\n"
    "Relay mirrors messages from one channel to another, in this server or "
    "across servers. Work through the sections below to go live:\n"
    "\n"
    "**1\\. Core** - Set a **Manager Role** to give trusted members the same full "
    "panel access an admin has without granting them Manage Server (only Manage "
    "Server can change it), and a **Log Channel** where the bot posts rules it had "
    "to switch off and premium changes.\n"
    "**2\\. Feature Toggles** - **Message Forwarding** is the master switch and "
    "starts on; turn it off to pause every rule. **Daily Limit Notice** posts a "
    "short message when the daily cap is reached, and the **Inbound Forward "
    "Allowlist** chooses which other servers may forward messages into this one.\n"
    "**3\\. Forwarding Rules** - Add a rule for each source to destination pair "
    "you want mirrored. This section also shows your active rules and how many "
    "messages have been forwarded today.\n"
    "**4\\. Premium** - Your plan and per-server limits (rules and daily "
    "forwards). Run `/premium status` for full details.\n"
    "\n"
    "**Holiday Artwork** is on by default; turn it off to keep the standard "
    "pictures all year.\n"
    "\n"
    "You can hide this guide any time with the button below."
)
OVERVIEW_FOOTER = ""

# How the /admin panel refusal names relay's delegated access role (engine default:
# "a configured Panel Access role", a setting relay does not have).
PANEL_ACCESS_ROLE_PHRASE = "the Manager Role"


# ── Helpers ──────────────────────────────────────────────────────────────────────

def _dig(settings: dict, path: str, default: Any = None) -> Any:
    """Read a dotted ``path`` out of the flat guild-settings dict."""
    cur: Any = settings
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return default if cur is None else cur


# ── Permission manifest (2026-12-29) ──────────────────────────────────────────────

# A Grant permissions button on the refusals the engine still makes without the manifest
# (the Create buttons). Manifest refusals and notes always carry it.
PERMISSION_GRANT_LINKS: bool = True


async def PERMISSION_VALUES(guild_id: int, paths) -> dict:
    """The stored settings at ``paths`` (storage/settings/permissions.py names them)."""
    settings = await guild_manager.get_guild_settings(str(guild_id))
    return {path: _dig(settings, path) for path in paths}


def PERMISSION_INCIDENTS():
    """The process-wide ``PermissionIncidents`` the runtime guard records into."""
    from storage.settings.incidents import get_incidents

    return get_incidents()


async def _stored_rules(guild_id: int):
    """This server's rules, or None when they cannot be told. Read, never created."""
    settings = await guild_manager.find_guild_settings(str(guild_id))
    return None if settings is None else settings.get("rules") or []


async def PERMISSION_TARGETS(guild_id: int, feature_key: str):
    """The rules this server still has, so the failure of a deleted one closes."""
    from storage.settings.permissions import RULE_FAILURE_FEATURES

    if feature_key not in RULE_FAILURE_FEATURES:
        return None
    rules = await _stored_rules(guild_id)
    return None if rules is None else [str(rule.get("rule_id")) for rule in rules]


# A rule's name may have 100 characters. With many rules failing at once the notices of
# Feature Toggles name up to a dozen of them, so a long name is cut there and on the panel's
# home line to keep both inside Discord's 4000 characters; the rules list shows it whole. Cut
# in the middle: names made by the wizard ("Forward from #a to #b") differ at the end.
_NOTICE_NAME_MAX = 40


def _notice_name(name: str) -> str:
    if len(name) <= _NOTICE_NAME_MAX:
        return name
    head = _NOTICE_NAME_MAX // 2 - 3
    return f"{name[:head].rstrip()}...{name[-(_NOTICE_NAME_MAX - head - 3):].lstrip()}"


async def PERMISSION_TARGET_NAMES(guild_id: int, targets) -> dict:
    """The names of the rules a failure is about."""
    wanted = {str(target) for target in targets}
    return {
        str(rule.get("rule_id")): _notice_name(str(rule.get("rule_name") or "(unnamed)"))
        for rule in await _stored_rules(guild_id) or []
        if str(rule.get("rule_id")) in wanted
    }


# ── Tier resolution ──────────────────────────────────────────────────────────────

async def resolve_panel_role(user: discord.Member, guild_id: int) -> str:
    """Return "admin" | "none" - the Relay panel has no Mod tier.

    Mirrors ``permissions.can_manage_guild_settings``: Administrator (or Manage
    Server) grants admin, and so does the configured ``manager_role_id``, which is
    a full delegation of panel access (relay's equivalent of the fleet's Panel
    Access Roles), not a limited tier. Anything else is "none".
    """
    perms = getattr(user, "guild_permissions", None)
    if perms is not None and (perms.administrator or perms.manage_guild):
        return "admin"
    settings = await guild_manager.get_guild_settings(str(guild_id))
    raw = settings.get("manager_role_id")
    if raw:
        try:
            mrid = int(raw)
        except (TypeError, ValueError):
            mrid = None
        # @everyone's id is the guild id and every member holds it, so a stored
        # @everyone must never grant the panel (found 2026-11-21; pickers refuse it).
        if mrid and mrid != int(guild_id) and any(r.id == mrid for r in getattr(user, "roles", [])):
            return "admin"
    return "none"


# ── Dashboard flags (setup-guide toggle, etc.) ───────────────────────────────────

async def get_setting(key: str, guild_id: int, default: Any = None):
    return await config_get(guild_id, key, default)


async def set_setting(key: str, value: Any, guild_id: int) -> None:
    await config_set(guild_id, key, value)


# ── Premium ──────────────────────────────────────────────────────────────────────

async def is_premium(guild_id: int) -> bool:
    return bool(await guild_manager.is_premium_guild(str(guild_id)))


# ── Cache invalidation ───────────────────────────────────────────────────────────

def invalidate_caches(guild_id: int) -> None:
    """Drop this guild's cached settings + premium status (writes already invalidate the
    settings cache; this also covers out-of-band edits)."""
    try:
        # The settings cache is the engine GuildConfigStore behind guild_manager (it
        # replaced the old settings_cache, whose name here raised and skipped the rest).
        guild_manager._settings_store.invalidate(str(guild_id))
        guild_manager._invalidate_premium(str(guild_id))
    except Exception as e:  # best-effort: never block a save
        logger.debug(f"invalidate_caches skipped for {guild_id}: {e}")


# ── Audit log ────────────────────────────────────────────────────────────────────

async def audit_log_entry(
    *,
    guild_id: int,
    actor_id: int,
    actor_name: str,
    section: str,
    key: str,
    old_value: object,
    new_value: object,
    action: str,
) -> None:
    """Record an admin-driven mutation via the bot's audit log
    (``log(category, guild_id, actor_id, action, payload)``).

    A change to the Forwarding Rules list (a panel delete) is filed under "rules", the
    category the dashboard's "Forwarding rules" filter reads; everything else is "settings".

    A Feature Toggles switch is an Enabled/Disabled choice whose saves the engine reports
    as choice lists (``["off"]``); they are recorded as the bools the setting stores, the
    same values its old Enable/Disable button recorded, because the dashboard's change
    history reads ``new_value`` as on/off and a non-empty list would always read as on.
    """
    if section == "features":
        # Lazy, as the engine's own seam lookups are: panel_configs pulls in the whole
        # panel engine, which this module must not load just by being imported.
        from .panel_configs import FEATURE_SWITCH_KEYS, switch_choice_as_bool
        if key in FEATURE_SWITCH_KEYS:
            old_value = switch_choice_as_bool(old_value)
            new_value = switch_choice_as_bool(new_value)
    from .panel_configs import HOLIDAY_ART_KEY, holiday_choice_as_bool
    if key == HOLIDAY_ART_KEY:
        # The same reason as the switches above: the change history reads new_value as on/off.
        old_value = holiday_choice_as_bool(old_value)
        new_value = holiday_choice_as_bool(new_value)
    await audit_log.log(
        "rules" if section == "forwarding_rules" else "settings",
        str(guild_id),
        str(actor_id),
        f"{action}:{section}.{key}",
        {
            "actor_name": actor_name,
            "section": section,
            "key": key,
            "old_value": old_value,
            "new_value": new_value,
        },
    )


# ── Config access (dotted-path over guild settings) ──────────────────────────────

async def config_get(guild_id: int, path: str, default=None):
    settings = await guild_manager.get_guild_settings(str(guild_id))
    return _dig(settings, path, default)


async def config_set(guild_id: int, path: str, value) -> bool:
    return await guild_manager.update_guild_settings(str(guild_id), {path: value})


async def config_unset(guild_id: int, path: str) -> bool:
    return await guild_manager.update_guild_settings(str(guild_id), {path: None})


# ── Collection access (inert - Relay's panel has no collection actions) ───────────

async def db_find(collection: str, query: dict, *, sort=None, limit: int | None = None) -> list[dict]:
    return []


async def db_count(collection: str, query: dict) -> int:
    return 0


async def db_delete_one(collection: str, query: dict) -> bool:
    return False


async def db_delete_many(collection: str, query: dict) -> int:
    return 0


async def db_update_one(collection: str, query: dict, update: dict, *, upsert: bool = False) -> bool:
    return False


async def db_insert_one(collection: str, doc: dict):
    return None
