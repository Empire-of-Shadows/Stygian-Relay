import logging
import time
from datetime import datetime, timezone
from typing import Optional

import discord
from discord.ext import commands

from storage.settings.collections import db_manager
from storage.settings.pending_purges import (
    REASON_RETRY,
    PendingPurgeStore,
    valid_guild_id,
)
from storage.permissions.guard import clear_setting_incidents, drain_incidents
from storage.settings.incidents import (
    INCIDENTS_COLLECTION_KEY,
    close_rule_incidents,
    get_incidents,
)
from storage.settings.permissions import (
    FORWARDING_DESTINATION,
    FORWARDING_SOURCE,
    LOG_CHANNEL_SETTING,
)
from storage.settings.production_app import owns_stored_data
from storage.bot_specific.relay import guild_manager, audit_log

logger = logging.getLogger("startup.bot")

error_notifier = None


def set_error_notifier(notifier):
    """Sets the global error notifier instance from Relay.py."""
    global error_notifier
    error_notifier = notifier


# Define intents required by the bot.
#
# Built up from none() rather than default(), so relay asks for exactly what it
# consumes and nothing else. Intents.default() dragged in roughly sixteen
# gateway bits with no listener behind them (moderation, expressions,
# integrations, webhooks, invites, voice states, reactions, typing, all three DM
# intents, scheduled events, automod, polls).
#
#   guilds          - on_guild_join/remove, on_guild_role_delete,
#                     on_guild_channel_delete, and the guild/channel cache every
#                     rule resolves against.
#   guild_messages  - on_message, which is the whole product.
#   message_content - privileged and load-bearing: forwarding a message means
#                     reading it.
#
# The members intent is deliberately NOT requested. Its one consumer was the
# rule wizard's cross-guild filter, which now settles a cache miss over REST
# (see admin/settings/forwarding_actions.py::_shares_guild). Entitlement and
# interaction events are delivered regardless of intents, so premium is
# unaffected.
intents = discord.Intents.none()
intents.guilds = True
intents.guild_messages = True
intents.message_content = True

bot = commands.AutoShardedBot(
    command_prefix=commands.when_mentioned,
    intents=intents,
    help_command=None,
    case_insensitive=True,
    # Safe default: never mass-ping @everyone or roles from bot-sent content; a place
    # that intentionally needs to must pass an explicit allowed_mentions override.
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
)

# Logging indent helper
s = " " * 5


# NOTE: Startup orchestration (command sync, database init, on_ready, and shutdown)
# is owned by Relay.py's unified startup sequence (mirrors the sibling EoS bots).
# This module only defines the bot instance and its guild lifecycle listeners.


async def initialize_existing_guilds():
    """Initialize database settings for all guilds the bot is currently in."""
    logger.info("🏰 Initializing settings for existing guilds...")

    initialized_count = 0
    for guild in bot.guilds:
        try:
            await guild_manager.setup_new_guild(str(guild.id), guild.name)
            initialized_count += 1
        except Exception as e:
            logger.error(f"❌ Failed to initialize guild {guild.name}: {e}")

    logger.info(f"✅ Initialized settings for {initialized_count}/{len(bot.guilds)} guilds")
    await switch_off_broken_rules()


async def _channel_is_gone(channel_id) -> bool:
    """True only when Discord says the channel does not exist. A channel the bot merely
    cannot see, or an unreachable Discord, is not proof of a deletion."""
    try:
        channel_id = int(channel_id)
    except (TypeError, ValueError):
        return False
    if bot.get_channel(channel_id) is not None:
        return False
    try:
        await bot.fetch_channel(channel_id)
    except discord.NotFound:
        return True
    except Exception as e:
        logger.debug(f"Could not check channel {channel_id}: {type(e).__name__}")
    return False


async def switch_off_broken_rules():
    """Catch up on channels and roles deleted while the bot was offline.

    Only the production application does this: "gone" is judged from this application's
    view of Discord, and the settings belong to production.
    """
    if not owns_stored_data(bot):
        return
    for guild in list(bot.guilds):
        if getattr(guild, "unavailable", False):
            continue
        try:
            settings = await guild_manager.find_guild_settings(str(guild.id)) or {}
            manager_role_id = settings.get("manager_role_id")
            if manager_role_id and guild.get_role(int(manager_role_id)) is None:
                await _clear_manager_role(guild, str(manager_role_id))
            log_channel_id = settings.get("master_log_channel_id")
            if log_channel_id and await _channel_is_gone(log_channel_id):
                await _clear_log_channel(str(guild.id), str(log_channel_id))
                settings = {**settings, "master_log_channel_id": None}
            for rule in settings.get("rules") or []:
                if not rule.get("is_active"):
                    continue
                for key in ("source_channel_id", "destination_channel_id"):
                    if await _channel_is_gone(rule.get(key)):
                        await _switch_rule_off(
                            settings, rule, CHANNEL_DELETED, {"channel_id": str(rule.get(key))})
                        break
                else:
                    allowed = _only_roles_allowed(rule)
                    if allowed and not any(guild.get_role(r) for r in allowed):
                        await _switch_rule_off(
                            settings, rule, ROLE_DELETED, {"role_ids": [str(r) for r in allowed]})
        except Exception as e:
            logger.error(f"❌ Could not check guild {guild.id} for deleted channels: {e}")


CHANNEL_DELETED = "referenced channel deleted"
ROLE_DELETED = "only allowed role deleted"

_NOTICE_TEXT = {
    CHANNEL_DELETED: "A channel it uses was deleted. Edit the rule to pick another one, then "
                     "resume it",
    ROLE_DELETED: "It only copied members with a role that was deleted, so there is nobody "
                  "left for it to copy. Edit the rule to choose who is copied, then resume it",
}


def _only_roles_allowed(rule: dict) -> list[int]:
    """The roles a rule is limited to, when roles are the only thing it is limited to."""
    filters = (rule.get("settings") or {}).get("author_filters") or {}
    if filters.get("allow_user_ids"):
        return []
    return [int(r) for r in filters.get("allow_role_ids") or [] if str(r).isdigit()]


async def _switch_rule_off(settings: dict, rule: dict, reason: str, details: dict) -> None:
    """Switch one rule off, record it, and tell the owning server's log channel."""
    rule_id = str(rule.get("rule_id"))
    if not await guild_manager.update_rule(rule_id, {"is_active": False}):
        logger.warning(f"Rule {rule_id} could not be switched off ({reason})")
        return
    name = rule.get("rule_name") or rule_id
    await audit_log.log(
        "rules", str(settings.get("guild_id")), "system", "auto_deactivate_rule",
        {"rule_id": rule_id, "rule_name": rule.get("rule_name") or "", "reason": reason, **details},
    )
    if reason == CHANNEL_DELETED:
        # A permission missing in a channel that is gone can never be granted.
        gone = str(details.get("channel_id"))
        sides = [feature.key for path, feature in (("source_channel_id", FORWARDING_SOURCE),
                                                   ("destination_channel_id", FORWARDING_DESTINATION))
                 if str(rule.get(path)) == gone]
        await close_rule_incidents(settings.get("guild_id"), rule_id, sides)
    cog = bot.get_cog("Forwarding")
    if cog is not None:
        from commands.help.help_content import DASHBOARD_URL
        await cog.post_paused_notice(
            settings,
            title="Forwarding rule switched off",
            description=(
                f"Rule **{name}** (`{rule_id}`) was switched off.\n\n"
                f"**Reason:** {_NOTICE_TEXT[reason]} from **Forwarding rules** on the "
                f"dashboard: {DASHBOARD_URL}"
            ),
        )


async def _clear_manager_role(guild, role_id: str) -> None:
    await guild_manager.update_guild_settings(str(guild.id), {"manager_role_id": None})
    await audit_log.log(
        "settings", str(guild.id), "system",
        "auto_clear_manager_role",
        {"prior_role_id": role_id, "reason": "role deleted"}
    )
    logger.info(f"🧹 Cleared dangling manager_role_id {role_id} for guild {guild.name}")


async def _clear_log_channel(guild_id: str, channel_id: str) -> None:
    await guild_manager.update_guild_settings(guild_id, {"master_log_channel_id": None})
    await audit_log.log(
        "settings", guild_id, "system",
        "auto_clear_log_channel",
        {"prior_channel_id": channel_id, "reason": "channel deleted"}
    )
    await clear_setting_incidents(guild_id, LOG_CHANNEL_SETTING, channel_id, None)


@bot.event
async def on_guild_join(guild):
    """Called when the bot joins a new guild."""
    logger.info(f"🤖 Bot joined guild: {guild.name} (ID: {guild.id})")

    # Back inside a purge window (one found while the bot was offline, or a retry):
    # nothing is deleted, the server keeps everything. Only the production application
    # clears a record: a development bot invited to a server production has LEFT would
    # otherwise cancel production's purge of it.
    if owns_stored_data(bot):
        try:
            if await PendingPurgeStore().clear(str(guild.id)):
                logger.info(f"Guild {guild.id} is back; its pending data purge is cancelled")
        except Exception as e:
            logger.error(f"❌ Could not cancel the pending data purge for guild {guild.id}: {type(e).__name__}")

    try:
        settings = await guild_manager.setup_new_guild(str(guild.id), guild.name)
        logger.info(f"✅ Auto-configured guild: {guild.name}")

        await send_welcome_message(guild, settings)

    except Exception as e:
        logger.error(f"❌ Failed to setup guild {guild.name}: {e}")


@bot.event
async def on_guild_role_delete(role):
    """Clear a deleted Manager Role, and switch off rules that copied only this role.

    Such a rule can copy nobody any more. Its list is left as it is: emptying it would
    make the rule copy everyone.
    """
    try:
        settings = await guild_manager.get_guild_settings(str(role.guild.id))
        manager_role_id = settings.get("manager_role_id")
        if manager_role_id and str(manager_role_id) == str(role.id):
            await _clear_manager_role(role.guild, str(role.id))
    except Exception as e:
        logger.error(f"❌ Error in on_guild_role_delete: {e}")
        return
    for rule in settings.get("rules") or []:
        try:
            allowed = _only_roles_allowed(rule)
            if not rule.get("is_active") or role.id not in allowed:
                continue
            if any(r != role.id and role.guild.get_role(r) for r in allowed):
                continue
            await _switch_rule_off(settings, rule, ROLE_DELETED, {"role_ids": [str(role.id)]})
        except Exception as e:
            logger.error(f"❌ Could not switch off rule {rule.get('rule_id')} after a role deletion: {e}")


@bot.event
async def on_guild_channel_delete(channel):
    """
    Clear master_log_channel_id and deactivate rules referencing this channel.

    Cross-guild rules can live in a different guild than the deleted channel,
    so the rule scan goes through `find_rules_referencing_channel` which
    queries every guild_settings doc by indexed channel id rather than
    only the deleted channel's own guild.
    """
    local_guild_id = str(channel.guild.id)
    # Each step on its own: one failure must not leave the other rules running.
    try:
        settings = await guild_manager.get_guild_settings(local_guild_id)
        # Always local: a log channel never references a foreign server's channel.
        log_channel_id = settings.get("master_log_channel_id")
        if log_channel_id and str(log_channel_id) == str(channel.id):
            await _clear_log_channel(local_guild_id, str(channel.id))
    except Exception as e:
        logger.error(f"❌ Error clearing the log channel in on_guild_channel_delete: {e}")

    # Cross-guild rule scan: a destination in this guild may belong to a
    # rule stored under a different source guild's settings doc.
    try:
        affected = await guild_manager.find_rules_referencing_channel(channel.id)
    except Exception as e:
        logger.error(f"❌ Error finding rules in on_guild_channel_delete: {e}")
        return
    for owning_guild_id, rule_id in affected:
        try:
            try:
                owner = await guild_manager.find_guild_settings(owning_guild_id) or {}
            except Exception as e:
                # Only the rule's name and the notice need this; the switch-off does not.
                logger.warning(f"Settings of guild {owning_guild_id} unreadable: {type(e).__name__}")
                owner = {}
            rule = next((r for r in owner.get("rules") or [] if str(r.get("rule_id")) == rule_id),
                        {"rule_id": rule_id})
            await _switch_rule_off(
                {**owner, "guild_id": owning_guild_id}, rule, CHANNEL_DELETED,
                {"channel_id": str(channel.id), "deleted_in_guild_id": local_guild_id},
            )
        except Exception as e:
            logger.error(f"❌ Could not switch off rule {rule_id} after a channel deletion: {e}")

    if affected:
        logger.info(
            f"🧹 {len(affected)} rule(s) referenced channel {channel.id} "
            f"(deleted in {channel.guild.name})"
        )


@bot.event
async def on_guild_remove(guild):
    """Called when the bot leaves a guild: its data is deleted at once (no grace window).

    A delete step that fails leaves a purge record due now, so the hourly sweep
    (commands/common/guild_purge.py) finishes the job once it has checked again that the
    bot is still not in the server.

    Only the production application deletes anything here. Another application (a
    development bot) can be invited to a production server and removed from it while the
    production bot stays: its removal says nothing about production's data, so it neither
    deletes nor writes a record.
    """
    logger.info(f"👋 Bot left guild: {guild.name} (ID: {guild.id})")

    if not owns_stored_data(bot):
        logger.info(f"Guild {guild.id}: not the production application, so its stored data is left alone")
        return
    if not await purge_guild_data(str(guild.id), guild.name):
        await _keep_for_retry(str(guild.id))


# The short-lived per-server records Relay keeps besides the settings document, all keyed by
# the STRING guild id. Each also expires on its own TTL (daily_counters 3 days after its day,
# runtime_state 24 hours after its last stamp), but a departed server's go with the rest:
# the policy lists what survives a removal, and these are not on it. Deleting today's
# daily_counters entry gives no fresh allowance on a re-invite, because the first read of
# the day seeds it again from the delivery records (message_logs), which are kept.
SHORT_LIVED_COLLECTIONS = ("daily_counters", "runtime_state")


async def purge_guild_data(guild_id: str, guild_name: str = "", *,
                           purge_at: Optional[int] = None) -> bool:
    """Delete everything Relay stores for one server. True when every step succeeded.

    The one delete path, used at once by ``on_guild_remove`` and by the purge sweep for a
    server whose purge record fell due. Deleted: the settings document (rules, log
    channel, manager role, the premium-lapse record) and ``user_permissions``
    (``guild_manager.remove_guild_data``), the server's unwritten usage counts, its
    ``usage_daily`` rows and ``guild_directory`` record, its ``daily_counters`` and
    ``runtime_state`` entries, its open permission failures and those other servers hold
    about it, and the forwarder's in-memory counters for it. Kept, by
    policy: delivery records (``message_logs``, 90-day TTL), blocked-message counters
    (``denial_counters``, 90-day TTL), audit entries (``audit_logs``, 365-day TTL), premium
    status and entitlement records (a record of a purchase), and members' own privacy
    choices (account-wide).

    Each step is isolated: a failure is logged (type only) and the rest still run. The bot
    being back in the server stops the purge before the next step, keeping whatever was not
    deleted yet. With ``purge_at`` (the sweep), the purge record is removed LAST, only when
    every step succeeded and only if it still holds that date. Idempotent: every step
    deletes by the server's id, so a rerun only finds less to remove.

    Only the production application deletes anything here, whoever calls
    (``owns_stored_data``, checked first on every call). A development bot on the same
    database is in none of the production servers, and it can be invited to a production
    server and removed from it while the production bot stays, so neither its sweep nor
    its own removal says anything about production's data. A refusal deletes nothing,
    writes no record and returns False.

    With ``purge_at`` the purge runs from a stored record, so one more check comes first:
    the record must still be on file with that same date (a rejoin removed it, or a newer
    removal replaced it: nothing is deleted).
    """
    gid = valid_guild_id(guild_id)
    if gid is None:
        logger.error(f"❌ Refusing a data purge for an id that names no server: {guild_id!r}")
        return False
    name = guild_name or gid

    if not owns_stored_data(bot):
        logger.info(f"Guild {gid}: not the production application, so nothing is purged")
        return False

    if purge_at is not None:
        try:
            record = await PendingPurgeStore().get(gid)
        except Exception as e:
            logger.error(f"❌ Could not read the purge record of guild {gid}: {type(e).__name__}")
            return False
        if record is None or record.get("purge_at") != purge_at:
            logger.info(f"Guild {gid}: its purge record changed since this purge was planned; nothing deleted")
            return False

    def _back() -> bool:
        if bot.get_guild(int(gid)) is None:
            return False
        logger.warning(f"Guild {gid} is back; its data purge stops here and keeps the rest")
        return True

    complete = True

    if _back():
        return False
    try:
        success = await guild_manager.remove_guild_data(gid, name)
        if success:
            logger.info(f"✅ Removed data for guild: {name}")
        else:
            complete = False
            logger.warning(f"⚠️ Partial cleanup for guild: {name}")
    except Exception as e:
        complete = False
        logger.error(f"❌ Error removing guild data for {name}: {type(e).__name__}")

    # A second look of our own: a settings document still stored is not done, whatever
    # remove_guild_data reported (it checks the same since 2026-12-09; this purge must not
    # remove its record on that one answer alone).
    try:
        left = await db_manager.get_collection_manager("guild_settings").collection.find_one(
            {"guild_id": gid}, {"_id": 1})
        if left is not None and not _back():
            complete = False
            logger.warning(f"⚠️ The settings of guild {gid} are still stored after the delete")
    except Exception as e:
        complete = False
        logger.error(f"❌ Could not confirm the settings of guild {gid} are gone: {type(e).__name__}")

    if _back():
        return False
    if not await remove_usage_records(gid):
        complete = False

    for key in SHORT_LIVED_COLLECTIONS:
        if _back():
            return False
        try:
            await db_manager.get_collection_manager(key).delete_many({"guild_id": gid})
        except Exception as e:
            complete = False
            logger.error(f"❌ Error removing {key} for guild {gid}: {type(e).__name__}")

    if _back():
        return False
    if not await remove_permission_records(gid):
        complete = False

    _forget_guild_in_memory(int(gid))

    if not complete:
        return False
    if purge_at is None:
        return True
    try:
        await PendingPurgeStore().finish(gid, purge_at)
    except Exception as e:
        logger.error(f"❌ Could not remove the purge record of guild {gid}: {type(e).__name__}")
        return False
    return True


# Today's copy count is what the daily limit is counted on, so a server emptying its own data
# keeps that one row; the days before it are deleted.
RESET_KEEPS_TODAY = ("daily_counters",)


async def reset_guild_data(guild) -> bool:
    """The admin panel's Delete Server Data (2026-12-30): empty a server the bot is STILL in
    and leave it on defaults. True only when every delete went through.

    The purge's own steps, minus today's row of ``RESET_KEEPS_TODAY``; what the purge keeps by policy is kept here
    too. Asked for by a Manage Server holder of this very server, so none of the purge's "is
    the bot really gone" checks apply. A failed step is logged by type, the rest still run, and
    running it again only finds less.
    """
    gid = str(guild.id)
    complete = True
    try:
        complete = await guild_manager.remove_guild_data(gid, guild.name)
    except Exception as e:
        complete = False
        logger.error(f"❌ Delete Server Data: settings failed for guild {gid}: {type(e).__name__}")
    if not await remove_usage_records(gid):
        complete = False
    for key in SHORT_LIVED_COLLECTIONS:
        query = {"guild_id": gid}
        if key in RESET_KEEPS_TODAY:
            query["date"] = {"$ne": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
        try:
            await db_manager.get_collection_manager(key).delete_many(query)
        except Exception as e:
            complete = False
            logger.error(f"❌ Delete Server Data: {key} failed for guild {gid}: {type(e).__name__}")
    if not await remove_permission_records(gid):
        complete = False
    _forget_guild_in_memory(guild.id)
    await _start_over(guild)
    return complete


async def _start_over(guild) -> None:
    """What a join stores for a server, written again after its data was emptied. Never raises:
    the settings are also created on the next read, and the server record by the hourly refresh."""
    try:
        await guild_manager.setup_new_guild(str(guild.id), guild.name)
    except Exception as e:
        logger.warning(f"Could not write default settings for guild {guild.id}: {type(e).__name__}")
    try:
        usage = bot.get_cog("UsageTracking")
        if usage is not None:
            await usage.on_guild_join(guild)
    except Exception as e:
        logger.warning(f"Could not save guild {guild.id}'s details again: {type(e).__name__}")


def _forget_guild_in_memory(guild_id: int) -> None:
    """Drop the forwarder's per-server counters (its own on_guild_remove does the same for a
    live removal; the sweep has no such event)."""
    cog = bot.get_cog("Forwarding")
    if cog is None:
        return
    for attr in ("_buckets", "_guild_sems", "_metrics"):
        state = getattr(cog, attr, None)
        if isinstance(state, dict):
            state.pop(guild_id, None)


async def _keep_for_retry(guild_id: str) -> None:
    """A live removal's delete did not finish: leave a purge record due now for the sweep."""
    now = int(time.time())
    try:
        await PendingPurgeStore().tombstone(guild_id, now, now=now, reason=REASON_RETRY)
        logger.warning(f"⚠️ Data purge of guild {guild_id} did not finish; the hourly sweep retries it")
    except Exception as e:
        logger.error(f"❌ Could not record the unfinished data purge of guild {guild_id}: {type(e).__name__}")


async def remove_permission_records(guild_id: str) -> bool:
    """Delete a departed server's open permission failures, and the ones other servers'
    rules hold about it (they name it and its channel). The store logs a failed delete and
    answers 0 like "nothing there", so what is left is looked up. True when none is.

    Failures still being written are waited for first, or they would land after the delete. A
    write the wait had to give up on may still land, so the purge is then not finished."""
    try:
        given_up = await drain_incidents(timeout=5)
        store = get_incidents()
        await store.forget_guild(guild_id)
        await store.forget_failures_in(guild_id)
        left = await db_manager.get_collection_manager(INCIDENTS_COLLECTION_KEY).collection.find_one(
            {"$or": [{"guild_id": guild_id}, {"failed_in": guild_id}]}, {"_id": 1})
    except Exception as e:
        logger.error(f"❌ Error removing permission records for guild {guild_id}: {type(e).__name__}")
        return False
    if left is not None:
        logger.warning(f"⚠️ Permission records about guild {guild_id} are still stored after the delete")
    return left is None and not given_up


async def remove_usage_records(guild_id: str) -> bool:
    """Delete a departed server's daily usage counts and its server-list record.

    Relay deletes a server's data the moment the bot is removed, so these go with it
    (both are written by commands/common/usage_tracking.py, keyed by the string id).
    The server's unwritten counts are dropped first (``forget`` also waits out a flush
    in flight), so no later flush can bring a day back, even after a failed one.
    Returns True when every step succeeded.
    """
    complete = True
    counter = getattr(bot, "usage_counter", None)
    if counter is not None:
        try:
            await counter.forget(guild_id)
        except Exception as e:
            complete = False
            logger.error(f"❌ Dropping unwritten usage counts for guild {guild_id} failed: {type(e).__name__}")
    for key in ("usage_daily", "guild_directory"):
        try:
            await db_manager.get_collection_manager(key).delete_many({"guild_id": guild_id})
        except Exception as e:
            complete = False
            logger.error(f"❌ Error removing {key} for guild {guild_id}: {e}")
    return complete


async def send_welcome_message(guild, settings):
    """Sends a welcome message to a new guild if enabled."""
    try:
        bot_settings_collection = db_manager.get_raw_collection("discord_forwarding_bot", "bot_settings")
        bot_settings = await bot_settings_collection.find_one({"_id": "global_config"})

        if not bot_settings or not bot_settings.get("welcome_message_enabled", True):
            return

        # Find a suitable channel to send the welcome message: the system channel, else the
        # first text channel. The welcome is an embed, so Embed Links is needed as well as
        # Send Messages - a channel with only the first used to swallow the welcome.
        def _can_welcome(ch) -> bool:
            perms = ch.permissions_for(guild.me)
            return perms.send_messages and perms.embed_links

        channel = guild.system_channel
        if not (channel and _can_welcome(channel)):
            for text_channel in guild.text_channels:
                if _can_welcome(text_channel):
                    channel = text_channel
                    break
            else:
                logger.warning(f"⚠️ No suitable channel found for welcome message in {guild.name}")
                return

        embed = discord.Embed(
            title="🤖 Stygian-Relay",
            description="Thanks for adding me to your server! I can forward messages between channels with advanced filtering.",
            color=discord.Color.green()
        )
        embed.add_field(
            name="Getting Started",
            value="Use `/admin panel` to open the configuration panel and create your first forwarding rule. You can also manage everything from the web dashboard at https://relay.eosofficial.club.",
            inline=False
        )
        embed.add_field(
            name="Key Features",
            value="• Cross-channel and cross-server message forwarding\n• Keyword, length and role filters\n• Media and link support\n• Members choose whether they are relayed",
            inline=False
        )
        embed.set_footer(text="Use /admin panel to configure Stygian-Relay")

        await channel.send(embed=embed)
        logger.info(f"📝 Sent welcome message to guild: {guild.name}")

    except Exception as e:
        logger.error(f"❌ Failed to send welcome message to {guild.name}: {e}")


def get_bot():
    return bot
