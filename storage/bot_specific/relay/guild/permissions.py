# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""
Permission checking utilities for guild settings management.

This module provides helper functions to check if a user has permission
to manage guild settings, including both administrator permissions and
the designated manager role.
"""
import discord
from typing import Optional
from .. import guild_manager
from ....error_text import describe_error, traceback_for
import logging

logger = logging.getLogger(__name__)


async def can_manage_guild_settings(
    interaction: discord.Interaction,
    guild_id: Optional[str] = None
) -> bool:
    """
    Check if a user has permission to manage guild settings.

    A user can manage settings if they either:
    1. Have the Administrator permission in the guild, OR
    2. Have the designated manager role (if configured)

    Args:
        interaction: The Discord interaction object
        guild_id: Optional guild ID (defaults to interaction.guild_id)

    Returns:
        bool: True if the user can manage settings, False otherwise
    """
    if not interaction.guild:
        logger.warning("Interaction has no guild context")
        return False

    # Use provided guild_id or get from interaction
    gid = guild_id or str(interaction.guild_id)

    # Check if user is an administrator
    if interaction.user.guild_permissions.administrator:
        return True

    # Check if user has the manager role
    try:
        guild_settings = await guild_manager.get_guild_settings(gid)
        manager_role_id = guild_settings.get("manager_role_id")

        if manager_role_id:
            # The stored id may be a string (current) or int (legacy); normalize before comparing.
            try:
                manager_role_id_int = int(manager_role_id)
            except (TypeError, ValueError):
                logger.warning(f"Malformed manager_role_id in guild {gid}: {manager_role_id!r}")
                return False

            if any(role.id == manager_role_id_int for role in interaction.user.roles):
                logger.info(
                    f"User {interaction.user.id} has manager role {manager_role_id_int} "
                    f"in guild {gid}"
                )
                return True
    except Exception as e:
        logger.error(f"Error checking manager role: {describe_error(e)}", exc_info=traceback_for(e))

    return False


async def get_permission_error_message(
    interaction: discord.Interaction,
    guild_id: Optional[str] = None
) -> str:
    """
    Get an appropriate error message when a user lacks permission.

    Args:
        interaction: The Discord interaction object
        guild_id: Optional guild ID (defaults to interaction.guild_id)

    Returns:
        str: Error message explaining permission requirements
    """
    gid = guild_id or str(interaction.guild_id)

    try:
        guild_settings = await guild_manager.get_guild_settings(gid)
        manager_role_id = guild_settings.get("manager_role_id")

        if manager_role_id:
            # Get the role name
            guild = interaction.guild
            manager_role = guild.get_role(int(manager_role_id))
            role_mention = manager_role.mention if manager_role else f"<@&{manager_role_id}>"

            return (
                f"❌ You need to be a server administrator or have the {role_mention} "
                f"role to manage server settings."
            )
    except Exception as e:
        logger.error(f"Error getting permission error message: {describe_error(e)}", exc_info=traceback_for(e))

    # Default message if no manager role is configured
    return "❌ You need to be a server administrator to manage server settings."
