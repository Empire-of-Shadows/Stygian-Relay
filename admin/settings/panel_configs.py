"""
PanelNode trees for the Stygian-Relay settings panel.

Defines four sections (core, features, forwarding_rules, premium) wired to
storage.bot_specific.relay.guild.guild_manager. The engine records every successful panel
write in the audit log with the member who made it; these handlers write nothing of their
own (they used to, which put two entries in the change history for every save).
"""

import re

import discord

from storage.bot_specific.relay import guild_manager

from ..auth import manage_guild_pre_check
from ..permission_checks import check_delegation_role
from ..views.panel_engine import PanelNode
from .forwarding_actions import make_forwarding_rules_node


# ─── Helpers ─────────────────────────────────────────────────────────────────

async def _settings(guild_id: int) -> dict:
    return await guild_manager.get_guild_settings(str(guild_id))


# ─── Core: manager role ──────────────────────────────────────────────────────

async def _get_manager_role(guild_id: int) -> list:
    v = (await _settings(guild_id)).get("manager_role_id")
    return [int(v)] if v else []


async def _set_manager_role(guild_id: int, values: list) -> bool:
    val = str(values[0]) if values else None
    return await guild_manager.update_guild_settings(str(guild_id), {"manager_role_id": val})


async def _clear_manager_role(guild_id: int) -> bool:
    return await guild_manager.update_guild_settings(str(guild_id), {"manager_role_id": None})


async def _validate_manager_role(guild: discord.Guild, values: list) -> str | None:
    """Refuse @everyone and integration-managed roles as the Manager Role.

    The role is a full delegation of admin access, so @everyone would make every member an
    admin, and an integration role would hand that access to whoever the integration gives
    it to (owner ruling 2026-11-21). The engine's delegation check (no hierarchy rule: the
    bot never assigns this role) says why, in the panel's own words. The engine runs this
    on a pick and after the inline Create button alike.
    """
    for rid in values:
        ok, err = check_delegation_role(guild, int(rid))
        if not ok:
            return err
    return None


# ─── Core: log channel ───────────────────────────────────────────────────────

async def _get_log_channel(guild_id: int) -> list:
    v = (await _settings(guild_id)).get("master_log_channel_id")
    return [int(v)] if v else []


async def _set_log_channel(guild_id: int, values: list) -> bool:
    val = str(values[0]) if values else None
    return await guild_manager.update_guild_settings(str(guild_id), {"master_log_channel_id": val})


async def _clear_log_channel(guild_id: int) -> bool:
    return await guild_manager.update_guild_settings(str(guild_id), {"master_log_channel_id": None})


# ─── Feature toggles ─────────────────────────────────────────────────────────

def _make_toggle_get(feature_key: str):
    async def _get(guild_id: int) -> bool:
        s = await _settings(guild_id)
        return bool(s.get("features", {}).get(feature_key, True))
    return _get


def _make_toggle_set(feature_key: str):
    async def _set(guild_id: int, enabled: bool) -> bool:
        return await guild_manager.update_guild_settings(
            str(guild_id), {f"features.{feature_key}": enabled}
        )
    return _set


# ─── Cross-guild inbound allowlist ───────────────────────────────────────────

async def _get_inbound_allow(guild_id: int) -> list:
    ids = await guild_manager.get_inbound_allowed(str(guild_id))
    if not ids:
        return []
    return [", ".join(str(x) for x in ids)]


def _validate_inbound_allow(raw: str):
    raw = (raw or "").strip()
    if not raw:
        return True, "", None
    parts = [p for p in re.split(r"[\s,]+", raw) if p]
    out = []
    for p in parts:
        if not p.isdigit():
            return False, None, f"Invalid guild ID: {p[:32]}"
        try:
            out.append(int(p))
        except ValueError:
            return False, None, f"Invalid guild ID: {p[:32]}"
    return True, ",".join(str(x) for x in out), None


async def _set_inbound_allow(guild_id: int, values: list) -> bool:
    raw = values[0] if values else ""
    ids = [int(x) for x in raw.split(",") if x] if raw else []
    return await guild_manager.set_inbound_allowed(str(guild_id), ids)


async def _clear_inbound_allow(guild_id: int) -> bool:
    return await guild_manager.set_inbound_allowed(str(guild_id), [])


# ─── Async descriptions for read-only / informational sections ───────────────

async def _forwarding_rules_description(guild: discord.Guild) -> str:
    """The live summary shown above the rules list (the list itself names every rule)."""
    gid = str(guild.id)
    rules = await guild_manager.get_guild_rules(gid)
    limits = await guild_manager.get_guild_limits(gid)
    daily = await guild_manager.get_daily_message_count(gid)
    active = [r for r in rules if r.get("is_active")]

    parts = [
        f"**Active rules:** {len(active)} / {limits['max_rules']}",
        f"**Messages forwarded today:** {daily:,} / {limits['daily_limit']:,}",
        "",
        "**Add Rule** creates one; the menu below deletes one. A paused rule is resumed "
        "from the dashboard's Forwarding rules page.",
    ]
    return "\n".join(parts)


async def _premium_description(guild: discord.Guild) -> str:
    gid = str(guild.id)
    state = await guild_manager.get_premium_state(gid)
    limits = await guild_manager.get_guild_limits(gid)
    limits_line = (
        f"**Limits:** {limits['max_rules']} active rules, "
        f"{limits['daily_limit']:,} forwarded messages a day"
    )

    # is_premium_guild re-checks the expiry; the stored state keeps saying premium after a
    # time-limited grant lapses until something recomputes it.
    if not state or not await guild_manager.is_premium_guild(gid):
        return (
            "**Status:** Free Tier\n"
            f"{limits_line}\n\n"
            "Premium raises both limits and removes the credit line from forwarded copies. "
            "It is not on sale yet.\n"
            "Run `/premium status` for full details."
        )

    tiers = state.get("tiers") or []
    tier_str = ", ".join(tiers) if tiers else (state.get("tier") or "Premium")
    expires = state.get("expires_at")
    if not expires:
        return (
            f"**Status:** ✨ Premium ({tier_str})\n"
            f"**Expires:** Never\n"
            f"{limits_line}\n\n"
            f"Run `/premium status` for full details."
        )
    expiry_str = expires.strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"**Status:** Premium ({tier_str})\n"
        f"**Expires:** {expiry_str}\n"
        f"{limits_line}\n\n"
        f"Run `/premium status` for full details."
    )


# ─── Tree ────────────────────────────────────────────────────────────────────

CORE_NODE = PanelNode(
    key="core",
    label="Core",
    kind="menu",
    description="Manager role and log channel.",
    # Picker settings open on this page, under the settings list.
    inline_pickers=True,
    children={
        # Deliberately NO requires_role_manage on manager_role: the bot never
        # assigns or edits this role - it only checks membership - and the
        # hierarchy rule would wrongly reject exactly the above-bot staff roles
        # an admin wants to delegate the panel to (decree precedent, 2026-08-17).
        "manager_role": PanelNode(
            key="manager_role",
            label="Manager Role",
            kind="role_select",
            # bindings.resolve_panel_role and dashboard/auth/panel_role.py grant "admin" to
            # holders; manage_guild_pre_check below and dashboard/routers/settings.py
            # refuse a change from anyone without Manage Server.
            description="Gives full admin access to the panel and dashboard. Only members with Manage Server can change it.",
            get_values=_get_manager_role,
            set_values=_set_manager_role,
            clear_values=_clear_manager_role,
            min_values=0,
            max_values=1,
            # Who has access is Manage Server's call, as on every other bot: a delegated
            # member must not hand the panel to another role or take it away.
            pre_check=manage_guild_pre_check,
            value_validator=_validate_manager_role,
        ),
        "log_channel": PanelNode(
            key="log_channel",
            label="Log Channel",
            kind="channel_select",
            # forward.py _auto_deactivate_rule posts here when it switches a failing rule
            # off; commands/premium/cog.py _post_change posts premium changes here
            # (through _resolve_log_channel, unless the env var PREMIUM_LOG_CHANNEL_ID is
            # set; it is not in production. The env var LOG_CHANNEL_ID is unrelated: it
            # is the error reporter's channel).
            description="Where the bot reports rules it switched off after repeated delivery failures, and premium changes.",
            get_values=_get_log_channel,
            set_values=_set_log_channel,
            clear_values=_clear_log_channel,
            # Only the bot posts here, so an announcement channel is offered too
            # (dashboard/routers/settings.py LOG_CHANNEL_TYPES is the same list).
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=0,
            max_values=1,
            # The bot posts here UNPROMPTED (rule auto-deactivation notices in
            # forward.py, premium change notices in the premium cog) and both
            # senders post EMBEDS inside try/except - so a channel missing these
            # degrades silently. Refuse it at save time instead (decree/IR
            # precedent). Destination channels for forwarding rules are validated
            # per-rule by the wizard itself and are not this leaf's concern.
            required_channel_perms=[
                "view_channel",
                "send_messages",
                "embed_links",
            ],
        ),
    },
)

FEATURES_NODE = PanelNode(
    key="features",
    label="Feature Toggles",
    kind="menu",
    description="Enable or disable individual bot features.",
    children={
        "forwarding": PanelNode(
            key="forwarding",
            label="Message Forwarding",
            kind="menu",
            description="Master switch for the message-forwarding feature. When disabled, no rules fire.",
            toggle_get=_make_toggle_get("forwarding_enabled"),
            toggle_set=_make_toggle_set("forwarding_enabled"),
        ),
        "notify_on_error": PanelNode(
            key="notify_on_error",
            label="Daily Limit Notice",
            kind="menu",
            # The stored key keeps its historical name (persisted data, renaming
            # it would need a migration for nothing), but the label and the
            # description say what the toggle actually gates: its only runtime
            # reader is the daily-forward-limit notice in
            # commands/forward/forward.py. Do not wire other notices to it
            # without renaming both again.
            description="When enabled, the bot posts a notice in the channel when this server's daily forwarding limit is reached.",
            toggle_get=_make_toggle_get("notify_on_error"),
            toggle_set=_make_toggle_set("notify_on_error"),
        ),
        "inbound_allowlist": PanelNode(
            key="inbound_allowlist",
            label="Inbound Forward Allowlist",
            kind="modal_input",
            description=(
                "Source guild IDs allowed to forward messages INTO this server "
                "via cross-guild rules. Comma- or space-separated. "
                "Empty = block all cross-guild inbound forwards. "
                "Same-server rules are unaffected."
            ),
            get_values=_get_inbound_allow,
            set_values=_set_inbound_allow,
            clear_values=_clear_inbound_allow,
            modal_title="Inbound Forward Allowlist",
            modal_label="Source Guild IDs",
            modal_placeholder="123456789012345678, 234567890123456789",
            modal_paragraph=True,
            modal_min_length=0,
            modal_max_length=2000,
            modal_required=False,
            modal_validator=_validate_inbound_allow,
        ),
    },
)

# The section IS the rules list - it opens directly into it, with Add Rule as a
# button in the list (owner ruling 2026-08-24; the old wrapper menu is gone).
FORWARDING_RULES_NODE = make_forwarding_rules_node(
    async_description=_forwarding_rules_description,
)

PREMIUM_NODE = PanelNode(
    key="premium",
    label="Premium",
    kind="menu",
    description="Premium subscription status (read-only).",
    async_description=_premium_description,
)

MAIN_PANEL = PanelNode(
    key="main",
    label="Stygian-Relay Settings",
    kind="menu",
    description="Configure the bot for this server.",
    children={
        "core": CORE_NODE,
        "features": FEATURES_NODE,
        "forwarding_rules": FORWARDING_RULES_NODE,
        "premium": PREMIUM_NODE,
    },
)
