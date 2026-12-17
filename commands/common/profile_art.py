"""The bot's own avatar and banner follow the holiday calendar.

The in-bot pictures switch per message (``utils/assets.py``). The bot's PROFILE is
different: one avatar and one banner for every server, changed through Discord's "modify
current user" call, which Discord limits to a few changes an hour. So this cog changes the
profile only when the wanted pictures differ from the ones it last applied, and remembers
what it applied in ``discord_forwarding_bot.ProfileArt`` (one document per application), never in
memory: a restart must not upload the same avatar again.

What is wanted: the calendar's holiday (``utils/holiday_art.current_holiday``) decides the
set, ``assets/holidays/<holiday>/avatars|banners/`` or the standard ``assets/avatars`` and
``assets/banners``. The per-server Holiday Artwork switch cannot apply here (a profile is
not per server). ``HOLIDAY_PROFILE_ART=off`` in the environment stops this cog from
touching the profile at all.

Each picture is tried as its animated GIF first and, if Discord answers that request with
a 4xx (it changed nothing), once more as the still PNG. Anything else that goes wrong
leaves the profile and the stored record as they were, and the next check (hourly) tries
again. A picture uploaded by hand in the Developer Portal is left alone until the wanted
set next changes, because the comparison is with what this cog applied, not with what
Discord shows.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import discord
from discord.ext import commands, tasks

from storage.log import get_logger
from storage.settings.collections import db_manager
from utils.assets import art_path
from utils.holiday_art import current_holiday

logger = get_logger("RelayArt")

#: Registry key of the collection holding what was last applied.
STATE_COLLECTION = "profile_art"

#: Environment switch: any of these values stops the cog from changing the profile.
ENV_SWITCH = "HOLIDAY_PROFILE_ART"
_OFF_VALUES = frozenset({"0", "off", "false", "no", "disabled"})

#: How often the calendar is compared with what was applied.
CHECK_MINUTES = 60

#: Per profile picture: the paths under ``assets/`` to try, in order (animated, then still).
PROFILE_PICTURES = {
    "avatar": ("avatars/bot-avatar.gif", "avatars/bot-avatar.png"),
    "banner": ("banners/bot-banner.gif", "banners/bot-banner.png"),
}

#: The stored name of the standard (no holiday) set.
STANDARD_SET = "standard"


def profile_art_switched_off() -> bool:
    """Has the operator switched automatic profile pictures off in the environment?"""
    return os.getenv(ENV_SWITCH, "").strip().lower() in _OFF_VALUES


def _fingerprint(path: Optional[Path]) -> Optional[str]:
    """A file's content hash, or None when it is missing or unreadable."""
    if path is None:
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        logger.warning(f"Profile picture {path.name} could not be read: {e}")
        return None


def wanted_profile(holiday: Optional[str]) -> dict[str, Any]:
    """What the profile should show for this holiday (None = the standard set): the set's
    name and, per picture, the fingerprint of its first-choice file. A picture whose file
    is missing has fingerprint None and is never uploaded."""
    wanted: dict[str, Any] = {"set": holiday or STANDARD_SET}
    for kind, choices in PROFILE_PICTURES.items():
        wanted[kind] = _fingerprint(art_path(choices[0], holiday))
    return wanted


def _read_choice(kind: str, holiday: Optional[str], choice: int) -> Optional[bytes]:
    """The bytes of one picture's nth choice, or None when that file is missing."""
    path = art_path(PROFILE_PICTURES[kind][choice], holiday)
    if path is None:
        return None
    try:
        return path.read_bytes()
    except OSError as e:
        logger.warning(f"Profile picture {path.name} could not be read: {e}")
        return None


def _nothing_changed_by(error: discord.HTTPException) -> bool:
    """Any HTTP 4xx: Discord refused the request and changed nothing."""
    status = getattr(error, "status", None)
    return isinstance(status, int) and 400 <= status < 500


async def sync_profile_art(bot: Any, now: Optional[datetime] = None) -> str:
    """Bring the bot's avatar and banner in line with the calendar, if they are not.

    Returns what happened, for the log and the tests: ``"off"`` (switched off in the
    environment), ``"not_ready"`` (no logged-in user yet), ``"state_unreadable"`` (the
    record could not be read, so nothing was risked), ``"current"`` (already applied),
    ``"applied"`` (changed and recorded), ``"failed"`` (Discord refused; tried again at
    the next check) or ``"unrecorded"`` (changed, but the record could not be written, so
    the next check uploads once more).
    """
    if profile_art_switched_off():
        return "off"
    user = getattr(bot, "user", None)
    application_id = getattr(bot, "application_id", None)
    if user is None or application_id is None:
        return "not_ready"

    holiday = current_holiday(now)
    wanted = wanted_profile(holiday)
    key = {"application_id": str(application_id)}
    try:
        state = await db_manager.get_collection_manager(STATE_COLLECTION).find_one(key) or {}
    except Exception as e:
        logger.warning(f"Profile art record could not be read, profile left as it is: {e}")
        return "state_unreadable"

    changed = [
        kind for kind in PROFILE_PICTURES
        if wanted[kind] is not None and wanted[kind] != state.get(kind)
    ]
    if not changed:
        return "current"

    used = None
    for choice, label in ((0, "animated"), (1, "still")):
        pictures = {kind: _read_choice(kind, holiday, choice) for kind in changed}
        pictures = {kind: data for kind, data in pictures.items() if data is not None}
        if len(pictures) != len(changed):
            continue  # this choice is missing a file: try the next one
        try:
            await user.edit(**pictures)
            used = label
            break
        except discord.HTTPException as e:
            if not _nothing_changed_by(e):
                logger.warning(f"Profile art ({wanted['set']}) could not be applied: {e}")
                return "failed"
            logger.info(
                f"Profile art ({wanted['set']}, {label}) refused "
                f"({getattr(e, 'status', '?')}/{getattr(e, 'code', '?')})"
            )
        except Exception as e:
            logger.warning(f"Profile art ({wanted['set']}) could not be applied: {e}")
            return "failed"
    if used is None:
        logger.warning(
            f"Profile art ({wanted['set']}) was not applied to {', '.join(changed)}; "
            f"trying again in {CHECK_MINUTES} minutes"
        )
        return "failed"

    logger.info(f"Profile art set to {wanted['set']} ({used}): {', '.join(changed)}")
    record = {kind: wanted[kind] for kind in changed}
    record.update({"set": wanted["set"], "format": used, "applied_at": datetime.now(timezone.utc)})
    try:
        await db_manager.get_collection_manager(STATE_COLLECTION).update_one(
            key, {"$set": record}, upsert=True,
        )
    except Exception as e:
        logger.warning(f"Profile art was applied but could not be recorded: {e}")
        return "unrecorded"
    return "applied"


class ProfileArt(commands.Cog):
    """Checks the calendar against the applied profile pictures, at start and hourly."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.refresh.start()

    async def cog_unload(self) -> None:
        self.refresh.cancel()

    @tasks.loop(minutes=CHECK_MINUTES)
    async def refresh(self) -> None:
        try:
            await sync_profile_art(self.bot)
        except Exception as e:  # the loop must outlive one bad check
            logger.error(f"Profile art check failed: {e}", exc_info=True)

    @refresh.before_loop
    async def _wait_until_ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(ProfileArt(bot))
