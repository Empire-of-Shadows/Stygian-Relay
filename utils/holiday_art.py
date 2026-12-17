"""Which holiday's artwork is showing, and whether a server wants it.

The in-bot pictures have a holiday version each, kept at
``assets/holidays/<holiday>/<the standard path>`` (see ``utils/assets.py``, which does the
file lookup). This module only answers two questions: which holiday the calendar says it
is, and whether a server has switched holiday artwork off.

The calendar (owner rules, 2026-12-16), by the date in ``HOLIDAY_TIMEZONE``:

- Halloween: all of October.
- Christmas: December 1 to December 25.
- New Year: December 26 to January 3. January 4 is back to the standard artwork.

The switch is per server: ``features.holiday_art_enabled`` on the server's settings
document, on unless an admin turned it off in the admin panel (Holiday Artwork). A missing
key reads as on, so no stored document needed changing.

The artwork is decoration, so nothing here may cost a message: a switch that cannot be
read counts as on, and a clock or time zone problem counts as "no holiday".
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

import pytz

from storage.log import get_logger

logger = get_logger("RelayArt")

#: One clock for every server: the day the artwork changes is a fleet date, not a
#: per-server setting.
HOLIDAY_TIMEZONE = "America/Chicago"

HALLOWEEN = "halloween"
CHRISTMAS = "christmas"
NEW_YEAR = "newyears"

#: Folder names under ``assets/holidays/``.
HOLIDAYS = (HALLOWEEN, CHRISTMAS, NEW_YEAR)

#: What an admin reads for each holiday.
HOLIDAY_LABELS = {
    HALLOWEEN: "Halloween",
    CHRISTMAS: "Christmas",
    NEW_YEAR: "New Year",
}

#: The key inside the settings document's ``features`` map holding the switch.
SWITCH_KEY = "holiday_art_enabled"


def _guild_manager() -> Any:
    """Relay's GuildManager, imported when asked so this module stays importable before
    storage is set up."""
    from storage.bot_specific.relay import guild_manager

    return guild_manager


def holiday_on(day: date) -> Optional[str]:
    """The holiday whose artwork shows on this calendar day, or None for the standard set."""
    if day.month == 10:
        return HALLOWEEN
    if day.month == 12:
        return CHRISTMAS if day.day <= 25 else NEW_YEAR
    if day.month == 1 and day.day <= 3:
        return NEW_YEAR
    return None


def current_holiday(now: Optional[datetime] = None) -> Optional[str]:
    """The holiday showing right now by the calendar alone (no server asked).

    ``now`` is for tests: an aware datetime is converted to ``HOLIDAY_TIMEZONE``, a naive
    one is read as already being in it. Never raises: a clock problem is "no holiday".
    """
    try:
        tz = pytz.timezone(HOLIDAY_TIMEZONE)
        if now is None:
            local = datetime.now(tz)
        elif now.tzinfo is None:
            local = now
        else:
            local = now.astimezone(tz)
        return holiday_on(local.date())
    except Exception as e:
        logger.warning(f"Could not work out the holiday date, showing the standard art: {e}")
        return None


async def holiday_art_enabled(guild_id: Any) -> bool:
    """Has this server left holiday artwork on? On when never set, and on when the
    setting cannot be read (a failed read must not change what a member is sent)."""
    if guild_id is None:
        return True
    try:
        # find_guild_settings, never get_guild_settings: the latter writes a default
        # document for any server it is asked about, and a picture must not create one
        # (a departed server would then look like it still holds settings).
        settings = await _guild_manager().find_guild_settings(str(guild_id))
        return bool(((settings or {}).get("features") or {}).get(SWITCH_KEY, True))
    except Exception as e:
        logger.debug(f"Holiday artwork switch unreadable for guild {guild_id}, treated as on: {e}")
        return True


async def set_holiday_art_enabled(guild_id: Any, enabled: bool) -> bool:
    """Store the server's switch (the admin panel's Holiday Artwork entry)."""
    manager = _guild_manager()
    gid = str(guild_id)
    # The write updates an existing document only. An admin is setting this in the panel,
    # so the bot is in the server: make sure its settings document exists first.
    await manager.get_guild_settings(gid)
    return bool(await manager.update_guild_settings(gid, {f"features.{SWITCH_KEY}": bool(enabled)}))


async def holiday_for_guild(guild_id: Any, now: Optional[datetime] = None) -> Optional[str]:
    """The holiday whose artwork this server is shown right now, or None for the standard
    set: the calendar's holiday, unless the server switched holiday artwork off. With no
    server (``guild_id`` None) the calendar alone decides."""
    holiday = current_holiday(now)
    if holiday is None:
        return None
    if not await holiday_art_enabled(guild_id):
        return None
    return holiday
