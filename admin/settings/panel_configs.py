"""
PanelNode trees for the Stygian-Relay settings panel.

Defines five sections (core, features, holiday_art, forwarding_rules, premium) wired to
storage.bot_specific.relay.guild.guild_manager, and Delete Server Data (server_data.py) under
the Danger Zone line. The engine records every successful panel
write in the audit log with the member who made it; these handlers write nothing of their
own (they used to, which put two entries in the change history for every save).
"""

import re
from datetime import datetime, timezone

import discord

from storage.bot_specific.relay import guild_manager
from storage.settings.permissions import (
    FORWARDING_SWITCH,
    LOG_CHANNEL,
    LOG_CHANNEL_SETTING,
    MANAGER_ROLE,
    MANAGER_ROLE_SETTING,
    RULE_FAILURE_FEATURES,
)
from utils.holiday_art import holiday_art_enabled, set_holiday_art_enabled

from ..auth import manage_guild_pre_check
from ..views.panel_engine import NOT_SET, PanelNode
from .forwarding_actions import (
    make_forwarding_rules_node,
    premium_cap_notes,
    rule_failure_notes,
    rule_failures_line,
)
from .server_data import DELETE_SERVER_DATA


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


# Each feature switch is a two-choice picker drawn on the Feature Toggles page itself
# (owner ruling 2026-12-04: no sub-menu that holds nothing but an on/off button). The
# choice is stored exactly as before: a real bool at features.<key>, a missing key
# reading as on, through the toggle helpers above.
_SWITCH_ON = "on"
_SWITCH_OFF = "off"
_SWITCH_OPTIONS = [(_SWITCH_ON, "Enabled"), (_SWITCH_OFF, "Disabled")]

# The Feature Toggles children that are switches. bindings.audit_log_entry records
# their changes as booleans, as the old Enable/Disable button did, because the
# dashboard's change history reads new_value as on/off.
FEATURE_SWITCH_KEYS = frozenset({"forwarding", "notify_on_error"})


def _make_switch_get(feature_key: str):
    is_on = _make_toggle_get(feature_key)

    async def _get(guild_id: int) -> list:
        return [_SWITCH_ON if await is_on(guild_id) else _SWITCH_OFF]
    return _get


def _make_switch_set(feature_key: str):
    write = _make_toggle_set(feature_key)

    async def _set(guild_id: int, values: list) -> bool:
        if not values or values[0] not in (_SWITCH_ON, _SWITCH_OFF):
            return False
        return await write(guild_id, values[0] == _SWITCH_ON)
    return _set


def switch_choice_as_bool(value):
    """A switch's choice list (``["on"]`` / ``["off"]``) as the bool it stores.

    Anything else is returned unchanged, so a value that is not a switch choice is
    recorded as it came.
    """
    if isinstance(value, (list, tuple)) and len(value) == 1 and value[0] in (_SWITCH_ON, _SWITCH_OFF):
        return value[0] == _SWITCH_ON
    return value


# ─── Cross-guild inbound allowlist ───────────────────────────────────────────

async def _get_inbound_allow(guild_id: int) -> list:
    ids = await guild_manager.get_inbound_allowed(str(guild_id))
    if not ids:
        return []
    return [", ".join(str(x) for x in ids)]


async def _inbound_allow_summary(guild_id: int) -> str:
    """The allowlist's line on Feature Toggles. A long list is counted, not printed: up to
    2000 characters of IDs and the notices of failing rules would not fit one message. The
    text box always shows the whole list."""
    ids = [str(x) for x in await guild_manager.get_inbound_allowed(str(guild_id)) or []]
    if not ids:
        return NOT_SET
    if len(ids) <= 5:
        return ", ".join(ids)
    return f"{', '.join(ids[:3])} and {len(ids) - 3} more"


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

    if limits.get("in_grace"):
        # Premium ended: more may be forwarding than may be switched on, so say both.
        ends = limits.get("grace_ends_at")
        until = f"until <t:{int(ends)}:f>" if ends else "for 3 days after premium ended"
        rules_line = (
            f"**Active rules:** {len(active)} switched on; up to {limits['run_max_rules']} "
            f"forward {until}, then {limits['free_max_rules']}. New rules can be switched on "
            f"up to {limits['max_rules']}."
        )
    else:
        rules_line = f"**Active rules:** {len(active)} / {limits['max_rules']}"
    parts = [
        rules_line,
        f"**Messages forwarded today:** {daily:,} / {limits['daily_limit']:,}",
        "",
    ]
    # Rules switched on beyond what premium allows right now stay on; this says which are
    # not forwarding (or stop soon, in the grace period) and goes away by itself.
    premium_note, _ = premium_cap_notes(rules, limits)
    if premium_note:
        parts += [premium_note, ""]
    # The list engine draws no notices, so the page says itself which rules a missing
    # permission stopped; Feature Toggles draws the full reasons and the Grant button.
    failing = rule_failures_line(len(await rule_failure_notes(gid, rules)))
    if failing:
        parts += [failing, ""]
    parts.append(
        "**Add Rule** creates one; the menu below deletes one. A paused rule is resumed "
        "from the dashboard's Forwarding rules page."
    )
    return "\n".join(parts)


async def _premium_description(guild: discord.Guild) -> str:
    gid = str(guild.id)
    # The plan shown comes from the same premium reading as the limits, so a server that is
    # premium by a live entitlement (its stored state not recomputed yet) never reads "Free".
    plan = await guild_manager.get_premium_plan(gid)
    limits = await guild_manager.get_guild_limits(gid)
    limits_line = (
        f"**Limits:** {limits['max_rules']} active rules, "
        f"{limits['daily_limit']:,} forwarded messages a day"
    )

    if limits.get("in_grace"):
        ends = limits.get("grace_ends_at")
        until = f"until <t:{int(ends)}:f>" if ends else "for 3 days after it ended"
        return (
            "**Status:** Premium has ended\n"
            f"**Now:** up to {limits['run_max_rules']} active rules forward and "
            f"{limits['daily_limit']:,} messages a day, {until}\n"
            f"**After that:** {limits['free_max_rules']} active rules and "
            f"{limits['free_daily_limit']:,} messages a day, until premium is renewed\n"
            f"**Switching rules on:** up to {limits['max_rules']} active rules (the free limit)\n\n"
            "Nothing is deleted or changed, and renewing premium brings everything back at once.\n"
            "Run `/premium status` for full details."
        )
    if limits.get("premium_expired"):
        return (
            "**Status:** Free Tier (premium has expired)\n"
            f"{limits_line}\n\n"
            "Rules switched on beyond the free limit stay on but do not forward until premium "
            "is renewed; **Forwarding Rules** marks them.\n"
            "Run `/premium status` for full details."
        )

    # The plan re-checks the expiry; the stored state keeps saying premium after a
    # time-limited grant lapses until something recomputes it.
    if not plan["premium"]:
        return (
            "**Status:** Free Tier\n"
            f"{limits_line}\n\n"
            "Premium raises both limits and removes the credit line from forwarded copies. "
            "It is not on sale yet.\n"
            "Run `/premium status` for full details."
        )

    tier_str = ", ".join(plan["tiers"])
    expires = plan["expires_at"]
    if not expires:
        return (
            f"**Status:** ✨ Premium ({tier_str})\n"
            f"**Expires:** Never\n"
            f"{limits_line}\n\n"
            f"Run `/premium status` for full details."
        )
    expiry_str = datetime.fromtimestamp(int(expires), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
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
    # The Log Channel is checked when it is picked; this re-checks the STORED one on
    # every draw and says what the bot has lost since, with a Grant permissions button when
    # it is missing server-wide, and shows a notice Discord refused there. The page has no
    # switch, so it is a note only: nothing is refused. The needs are declared once, in
    # storage/settings/permissions.py.
    permission_feature=LOG_CHANNEL.key,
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
            # The role is a full delegation of admin access, so the manifest refuses
            # @everyone and integration-managed roles (owner ruling 2026-11-21), on a pick
            # and after the inline Create button alike.
            permission_feature=MANAGER_ROLE.key,
            permission_setting=MANAGER_ROLE_SETTING,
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
            # The bot posts EMBEDS here UNPROMPTED (rule auto-deactivation notices in
            # forward.py, premium notices), so a channel it cannot post them in is
            # refused at save time (the manifest's Log Channel needs). A rule's channels
            # are judged by the wizard, not by this leaf.
            permission_setting=LOG_CHANNEL_SETTING,
        ),
    },
)

FEATURES_NODE = PanelNode(
    key="features",
    label="Feature Toggles",
    kind="menu",
    description="Enable or disable individual bot features.",
    # The two switches are Enabled/Disabled choices drawn on this page, under the
    # settings list; the allowlist text box opens over it as before.
    inline_pickers=True,
    # The rules a missing permission stopped, each with its reason and, when the permission is
    # missing server-wide, a Grant permissions button. They are drawn here, beside the
    # Message Forwarding switch, because the Forwarding Rules section is a list and the
    # engine draws notices on menus only; the list marks the same rules in its lines.
    permission_incident_features=RULE_FAILURE_FEATURES,
    children={
        "forwarding": PanelNode(
            key="forwarding",
            label="Message Forwarding",
            kind="option_select",
            description="Master switch for the message-forwarding feature. When disabled, no rules fire.",
            # No "(Default)" label: the engine would then summarize the default choice
            # as "Default", and this page must say Enabled or Disabled.
            options=_SWITCH_OPTIONS,
            get_values=_make_switch_get("forwarding_enabled"),
            set_values=_make_switch_set("forwarding_enabled"),
            min_values=1,
            max_values=1,
            # Saved Disabled, no rule runs, so the rules' open failures close. Going on is
            # never refused: the rule features are checked only while the bot runs.
            permission_switch=FORWARDING_SWITCH,
        ),
        "notify_on_error": PanelNode(
            key="notify_on_error",
            label="Daily Limit Notice",
            kind="option_select",
            # The stored key keeps its historical name (persisted data, renaming
            # it would need a migration for nothing), but the label and the
            # description say what the switch actually gates: its only runtime
            # reader is the daily-forward-limit notice in
            # commands/forward/forward.py. Do not wire other notices to it
            # without renaming both again.
            description="When enabled, the bot posts a notice in the channel when the daily forwarding limit is reached.",
            options=_SWITCH_OPTIONS,
            get_values=_make_switch_get("notify_on_error"),
            set_values=_make_switch_set("notify_on_error"),
            min_values=1,
            max_values=1,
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
            summary_builder=_inbound_allow_summary,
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

# ─── Holiday artwork ─────────────────────────────────────────────────────────
# The per-server switch for the holiday versions of the bot's pictures
# (utils/holiday_art.py), stored at features.holiday_art_enabled (missing = on). A
# top-level leaf like the other bots' entry, so ``blurb`` is its dashboard select option
# (100-char cap). bindings.audit_log_entry records its saves as the bool it stores.
HOLIDAY_ART_KEY = "holiday_art"


async def _get_holiday_art(guild_id: int) -> list:
    return ["true" if await holiday_art_enabled(guild_id) else "false"]


async def _set_holiday_art(guild_id: int, values: list) -> bool:
    if not values or values[0] not in ("true", "false"):
        return False
    return await set_holiday_art_enabled(guild_id, values[0] == "true")


def holiday_choice_as_bool(value):
    """The Holiday Artwork choice list (``["true"]`` / ``["false"]``) as the bool it
    stores; anything else is returned unchanged."""
    if isinstance(value, (list, tuple)) and len(value) == 1 and value[0] in ("true", "false"):
        return value[0] == "true"
    return value


HOLIDAY_ART_NODE = PanelNode(
    key=HOLIDAY_ART_KEY,
    label="Holiday Artwork",
    kind="option_select",
    blurb="Show Halloween, Christmas and New Year pictures on their dates.",
    description=(
        "The pictures in the bot's messages change for the holidays: Halloween all of "
        "October, Christmas from December 1 to 25, and New Year from December 26 to "
        "January 3. Choose **Off** to keep the standard pictures all year in this server. "
        "The bot's avatar and banner are not part of this setting."
    ),
    options=[("true", "On"), ("false", "Off")],
    get_values=_get_holiday_art,
    set_values=_set_holiday_art,
    min_values=1,
    max_values=1,
)


MAIN_PANEL = PanelNode(
    key="main",
    label="Stygian-Relay Settings",
    kind="menu",
    description="Configure the bot for this server.",
    children={
        "core": CORE_NODE,
        "features": FEATURES_NODE,
        "holiday_art": HOLIDAY_ART_NODE,
        "forwarding_rules": FORWARDING_RULES_NODE,
        "premium": PREMIUM_NODE,
        "delete_server_data": DELETE_SERVER_DATA,
    },
    dividers=(("danger", "Danger Zone"),),
)
