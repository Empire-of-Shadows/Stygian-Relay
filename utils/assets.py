"""Central lookup for Stygian-Relay's in-bot artwork under ``assets/``, and how the bot sends
it: ``send_with_art`` for the bot's own messages, ``relay_picture`` for the panels the vendored
admin engine draws (the engine sends those pictures itself).

Every picture is a square crest, so it goes where /help puts its crest: the thumbnail of an
embed, or the accessory beside the first text of a Components v2 notice. The art is never
allowed to cost a message: ``send_with_art`` sends the message exactly as it was built,
without the picture, when the bot may not attach files there, when the file is missing, or
when Discord refuses the send WITH the file with any 4xx (then it sends again without it). A forwarded copy of a member's message never carries art.

Upload once (discord.py 2.7, checked in the installed package): editing a message without
``attachments=`` keeps the attachments it already has, so an edit never re-uploads a
picture; ``attachments=[new_file]`` replaces every existing attachment with that list. A
message that changes to a DIFFERENT picture passes ``attachments=[new_file]`` (replaced, not
stacked); one that keeps its picture passes no ``attachments`` at all. None of the messages
sent through ``send_with_art`` is edited after it is sent.

Holiday versions (2026-12-17): every picture has a Halloween, Christmas and New Year version
at ``assets/holidays/<holiday>/<the standard path>``, same file name. Which one a server is
shown is ``utils/holiday_art.holiday_for_guild`` (the calendar, unless the server switched
Holiday Artwork off in the admin panel). ``send_with_art`` takes the server as ``guild_id=``;
``relay_picture`` returns an async callable that takes the server id, which the admin engine
calls with the server it is drawing for. A holiday file that is missing falls back to the
standard picture, and the file is always sent under its standard name.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import discord

from utils.holiday_art import holiday_for_guild

logger = logging.getLogger("RelayArt")

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
RELAY_FOLDER = "relay"
RELAY_DIR = ASSETS_DIR / RELAY_FOLDER
#: Holiday versions live at ``assets/holidays/<holiday>/<the standard path>``.
HOLIDAYS_FOLDER = "holidays"

# The pictures in use, each named once here. tests/test_relay_art.py fails when a file under
# assets/relay/ has no constant here that some message actually uses.
ART_ACTIVE = "relay_active.gif"    # "Rule created" (admin/settings/forwarding_actions.py)
ART_PAUSED = "relay_paused.png"    # a rule the bot switched off (commands/forward/forward.py)
ART_ERROR = "relay_error.png"      # the Add-Rule wizard's channel refusals
ART_LIMIT = "relay_limit.png"      # "Rule limit reached" and "Premium has ended"
ART_PREMIUM = "relay_premium.png"  # /premium status (commands/premium/cog.py)
# Drawn by the vendored admin engine through relay_picture (below), not by send_with_art:
ART_PRIVACY = "privacy_shield.png"  # the /privacy panel (commands/privacy/privacy_cog.py)


def art_path(relative: str, holiday: Optional[str] = None) -> Optional[Path]:
    """The file for a picture named by its path under ``assets/`` (``help_overview.gif``,
    ``avatars/bot-avatar.gif``): the holiday's version when ``holiday`` is given and that
    file exists, else the standard one, else None."""
    if holiday:
        seasonal = ASSETS_DIR / HOLIDAYS_FOLDER / holiday / relative
        if seasonal.is_file():
            return seasonal
    path = ASSETS_DIR / relative
    return path if path.is_file() else None


def relay_asset(filename: str, holiday: Optional[str] = None) -> Optional[Path]:
    """A crest under ``assets/relay/``: the holiday's version when ``holiday`` is given and
    that file exists, else the standard one, else None."""
    if holiday:
        seasonal = ASSETS_DIR / HOLIDAYS_FOLDER / holiday / RELAY_FOLDER / filename
        if seasonal.is_file():
            return seasonal
    path = RELAY_DIR / filename
    return path if path.is_file() else None


def relay_picture(filename: str) -> Callable[..., Awaitable[Optional[Path]]]:
    """A ``picture=`` source for the vendored admin engine (``PanelNode.picture``,
    ``PrivacyPanelConfig.picture``): an async callable taking the id of the server the screen
    is drawn in (None outside one), resolved by the engine on every draw, returning that
    server's version of the picture or None when the file is missing. The engine itself
    handles Attach Files, DMs, a refused upload, upload-once, replacement and removal."""
    async def _resolve(guild_id: Any = None) -> Optional[Path]:
        return relay_asset(filename, await holiday_for_guild(guild_id))
    return _resolve


def attachment_url(filename: str) -> str:
    """How an embed or a component points at a file sent with the same message."""
    return f"attachment://{filename}"


def relay_art_file(filename: str, holiday: Optional[str] = None) -> Optional[discord.File]:
    """A NEW ``discord.File`` for one send (a File is read to its end by the send that
    carries it, so it is never reused), the holiday's version when there is one, under the
    standard file name, or None when the picture is missing or unreadable."""
    path = relay_asset(filename, holiday)
    if path is None:
        return None
    try:
        return discord.File(path, filename=filename)
    except OSError as e:
        logger.warning("Relay art %s could not be opened, sending without it: %s", filename, e)
        return None


def interaction_can_attach(interaction: Any) -> bool:
    """May a reply to this interaction carry a file? Discord checks Attach Files even on an
    ephemeral reply. ``app_permissions`` is what the bot holds where the interaction
    happened; missing data counts as allowed (the send falls back if Discord says no)."""
    perms = getattr(interaction, "app_permissions", None)
    return perms is None or bool(getattr(perms, "attach_files", False))


def channel_can_attach(channel: Any) -> bool:
    """May the bot attach a file in this channel? Unknown counts as allowed (the send falls
    back if Discord says no)."""
    me = getattr(getattr(channel, "guild", None), "me", None)
    permissions_for = getattr(channel, "permissions_for", None)
    if me is None or permissions_for is None:
        return True
    try:
        perms = permissions_for(me)
    except Exception:
        return True
    return bool(getattr(perms, "attach_files", False))


def _add_thumbnail(kwargs: dict, url: str) -> bool:
    """Put the picture on the message these send kwargs build, in place. False (and nothing
    changed) when the message is not a shape this knows: an embed without a thumbnail, or a
    LayoutView holding one Container whose first item is a TextDisplay."""
    embed = kwargs.get("embed")
    if isinstance(embed, discord.Embed):
        if embed.thumbnail.url:
            return False
        embed.set_thumbnail(url=url)
        return True
    view = kwargs.get("view")
    if not isinstance(view, discord.ui.LayoutView):
        return False
    containers = [c for c in view.children if isinstance(c, discord.ui.Container)]
    if len(containers) != 1:
        return False
    container = containers[0]
    items = list(container.children)
    if not items or not isinstance(items[0], discord.ui.TextDisplay):
        return False
    # The same text, now beside the crest (the /help header layout). Nothing else moves.
    header = discord.ui.Section(
        discord.ui.TextDisplay(items[0].content),
        accessory=discord.ui.Thumbnail(media=url),
    )
    container.clear_items()
    container.add_item(header)
    for item in items[1:]:
        container.add_item(item)
    return True


def _refused_for_the_file(error: discord.HTTPException) -> bool:
    """A refusal the picture is known to cause: no permission (403, for example no Attach
    Files) or a body too large (413 / code 40005)."""
    return (
        isinstance(error, discord.Forbidden)
        or getattr(error, "status", None) == 413
        or getattr(error, "code", None) == 40005
    )


def _refused_by_discord(error: discord.HTTPException) -> bool:
    """Any 4xx: Discord answered and refused the request, so no message was created and
    the same message can be sent once more without the picture. A 5xx is not a refusal
    (the message may exist), so it never qualifies."""
    status = getattr(error, "status", None)
    return isinstance(status, int) and 400 <= status < 500


async def send_with_art(
    send: Callable[..., Awaitable[Any]],
    filename: str,
    build: Callable[[], dict],
    *,
    can_attach: bool = True,
    guild_id: Any = None,
) -> Any:
    """Send a message with a relay picture as its thumbnail, never at the message's cost.

    ``build()`` returns the send kwargs of the message exactly as it is without art (an
    ``embed=`` or a ``view=`` LayoutView, plus anything else such as ``ephemeral=``); it is
    called again, for a clean copy, only when the send with the picture is refused. The
    message is sent without the picture, as built, when ``can_attach`` is False, the file
    is missing, or the message has no place for it. A send refused WITH the picture by any
    4xx (a 4xx is answered before Discord creates the message, so this cannot post twice)
    is sent once more without it; a 5xx or any non-HTTP failure, and any failure of the
    send without the picture, is raised to the caller as before.

    ``guild_id`` is the server the message is for: it decides whether the holiday version of
    the picture goes out (``holiday_for_guild``). Every caller passes it; without it the
    calendar alone decides, which would ignore a server's Holiday Artwork switch.
    """
    kwargs = build()
    art = relay_art_file(filename, await holiday_for_guild(guild_id)) if can_attach else None
    if art is None:
        return await send(**kwargs)
    try:
        if not _add_thumbnail(kwargs, attachment_url(filename)):
            return await send(**kwargs)
        try:
            return await send(file=art, **kwargs)
        except discord.HTTPException as e:
            if not _refused_by_discord(e):
                raise
            if _refused_for_the_file(e):
                logger.info(
                    "Send with relay art %s refused (%s); sending the message without it",
                    filename, getattr(e, "status", "?"),
                )
            else:
                logger.warning(
                    "Send with relay art %s refused (status %s, code %s); sending the"
                    " message without it",
                    filename, getattr(e, "status", "?"), getattr(e, "code", "?"),
                )
        return await send(**build())
    finally:
        art.close()
