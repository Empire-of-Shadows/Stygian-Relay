"""Whether this process is the production bot, the only one that may delete a server's data
for a removal it did not see happen (bot-owned seam module, NOT vendored).

"The bot left this server" is decided from the guild cache and from ``fetch_guild``, and both
answer for whichever Discord application this process is logged in as. A different
application pointed at the same database (a development or test bot) is in none of the
production servers, so without this check it would find every one of them "departed" and,
48 hours later, delete every community's data.

So the departed-server check (``commands/common/guild_purge.py``) and the one delete path
(``startup.bot.purge_guild_data``, on every call, with or without ``purge_at``) first ask
``owns_stored_data``. The live events ask too (final review 2026-12-09): a
development bot can be invited to a production server and removed from it while the
production bot stays, so in any other process ``on_guild_remove`` deletes nothing and
``on_guild_join`` clears no record. The server directory (``guild_directory``) is written
only here as well (``commands/common/usage_tracking.py``): another application's sync and
hourly refresh would mark every production server it is not in as left. A development bot
therefore never purges anything, not even its own test server, and its directory stays
empty.

The id is a constant on purpose, not configuration: no environment variable can make another
application the owner. It is public, not a secret: it is the ``client_id`` of the bot's own
invite link (``README.md``). It is NOT ``commands/premium/settings/config.py``
``APPLICATION_ID``, which is read from the environment (the deployment may set it to any
application). ``None`` refuses everything until the owner sets it.
"""

from __future__ import annotations

from typing import Any, Optional

from storage.log import get_logger

#: The production Stygian Relay application (README.md "Add Stygian Relay to your server":
#: https://discord.com/oauth2/authorize?client_id=1436174302385930330).
PRODUCTION_APPLICATION_ID: Optional[int] = 1436174302385930330

logger = get_logger("ProductionApp")

# The refusals already warned about in this process: one warning each, not one per sweep.
_warned: set = set()


def _snowflake(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def owns_stored_data(bot: Any) -> bool:
    """True only when this process is logged in as the production application.

    A missing constant, an application id not known yet (before login), or any other
    application is a refusal, logged once per process for each distinct pair of ids.
    """
    expected = _snowflake(PRODUCTION_APPLICATION_ID)
    try:
        actual = _snowflake(getattr(bot, "application_id", None))
    except Exception:
        actual = None
    if expected is not None and actual is not None and actual == expected:
        return True
    key = (expected, actual)
    if key not in _warned:
        _warned.add(key)
        if expected is None:
            reason = "no production application id is set in storage/settings/production_app.py"
        elif actual is None:
            reason = "this process does not know its own application id yet"
        else:
            reason = f"this process is application {actual}, the production bot is {expected}"
        logger.warning(
            f"Server data upkeep is switched off in this process: {reason}. "
            f"No server's data is purged or scheduled for purging, and the server "
            f"directory is not written."
        )
    return False
