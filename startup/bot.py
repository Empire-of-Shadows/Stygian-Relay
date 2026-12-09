import logging

import discord
from discord.ext import commands

from storage.settings.collections import db_manager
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


@bot.event
async def on_guild_join(guild):
    """Called when the bot joins a new guild."""
    logger.info(f"🤖 Bot joined guild: {guild.name} (ID: {guild.id})")

    try:
        settings = await guild_manager.setup_new_guild(str(guild.id), guild.name)
        logger.info(f"✅ Auto-configured guild: {guild.name}")

        await send_welcome_message(guild, settings)

    except Exception as e:
        logger.error(f"❌ Failed to setup guild {guild.name}: {e}")


@bot.event
async def on_guild_role_delete(role):
    """If the deleted role was the manager_role_id, clear it."""
    try:
        guild_id = str(role.guild.id)
        settings = await guild_manager.get_guild_settings(guild_id)
        manager_role_id = settings.get("manager_role_id")
        if manager_role_id and str(manager_role_id) == str(role.id):
            await guild_manager.update_guild_settings(guild_id, {"manager_role_id": None})
            await audit_log.log(
                "settings", guild_id, "system",
                "auto_clear_manager_role",
                {"prior_role_id": str(role.id), "reason": "role deleted"}
            )
            logger.info(f"🧹 Cleared dangling manager_role_id {role.id} for guild {role.guild.name}")
    except Exception as e:
        logger.error(f"❌ Error in on_guild_role_delete: {e}")


@bot.event
async def on_guild_channel_delete(channel):
    """
    Clear master_log_channel_id and deactivate rules referencing this channel.

    Cross-guild rules can live in a different guild than the deleted channel,
    so the rule scan goes through `find_rules_referencing_channel` which
    queries every guild_settings doc by indexed channel id rather than
    only the deleted channel's own guild.
    """
    try:
        local_guild_id = str(channel.guild.id)
        settings = await guild_manager.get_guild_settings(local_guild_id)

        # Clear log channel if it pointed here. (Always local - log channels
        # are stored per-guild and never reference foreign channels.)
        log_channel_id = settings.get("master_log_channel_id")
        if log_channel_id and str(log_channel_id) == str(channel.id):
            await guild_manager.update_guild_settings(local_guild_id, {"master_log_channel_id": None})
            await audit_log.log(
                "settings", local_guild_id, "system",
                "auto_clear_log_channel",
                {"prior_channel_id": str(channel.id), "reason": "channel deleted"}
            )

        # Cross-guild rule scan: a destination in this guild may belong to a
        # rule stored under a different source guild's settings doc.
        affected = await guild_manager.find_rules_referencing_channel(channel.id)
        for owning_guild_id, rule_id in affected:
            await guild_manager.update_rule(rule_id, {"is_active": False})
            await audit_log.log(
                "rules", owning_guild_id, "system",
                "auto_deactivate_rule",
                {"rule_id": rule_id, "reason": "referenced channel deleted",
                 "channel_id": str(channel.id),
                 "deleted_in_guild_id": local_guild_id}
            )

        if affected:
            logger.info(
                f"🧹 Deactivated {len(affected)} rule(s) referencing channel {channel.id} "
                f"(deleted in {channel.guild.name})"
            )
    except Exception as e:
        logger.error(f"❌ Error in on_guild_channel_delete: {e}")


@bot.event
async def on_guild_remove(guild):
    """Called when the bot leaves a guild."""
    logger.info(f"👋 Bot left guild: {guild.name} (ID: {guild.id})")

    try:
        success = await guild_manager.remove_guild_data(str(guild.id), guild.name)
        if success:
            logger.info(f"✅ Removed data for guild: {guild.name}")
        else:
            logger.warning(f"⚠️ Partial cleanup for guild: {guild.name}")

    except Exception as e:
        logger.error(f"❌ Error removing guild data for {guild.name}: {e}")

    await remove_usage_records(str(guild.id))


async def remove_usage_records(guild_id: str) -> None:
    """Delete a departed server's daily usage counts and its server-list record.

    Relay deletes a server's data the moment the bot is removed, so these go with it
    (both are written by commands/common/usage_tracking.py, keyed by the string id).
    The server's unwritten counts are dropped first (``forget`` also waits out a flush
    in flight), so no later flush can bring a day back, even after a failed one.
    """
    counter = getattr(bot, "usage_counter", None)
    if counter is not None:
        try:
            await counter.forget(guild_id)
        except Exception as e:
            logger.error(f"❌ Dropping unwritten usage counts for guild {guild_id} failed: {type(e).__name__}")
    for key in ("usage_daily", "guild_directory"):
        try:
            await db_manager.get_collection_manager(key).delete_many({"guild_id": guild_id})
        except Exception as e:
            logger.error(f"❌ Error removing {key} for guild {guild_id}: {e}")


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
