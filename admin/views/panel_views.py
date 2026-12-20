# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""
Admin Panel Session - Synced timeout expiry across messages.

Provides PanelSession which manages a single shared timeout timer for both
Message 1 (overview) and Message 2 (settings). Any interaction on either
message resets the timer; both expire together.

Also home to the optional screen picture (``PanelNode.picture`` and
``PrivacyPanelConfig.picture``): ``ScreenPicture`` tracks which picture one panel
message carries and draws every screen on that message, so a picture is uploaded
with each draw of a pictured screen (replacing the message's files, never stacked),
removed when a screen without one is drawn, and not tried again once Discord has
refused it.
"""

import asyncio
import inspect
import logging
import os
import re
import weakref
from pathlib import Path
from typing import Callable, Optional, Union

import discord

from .base import (
    build_notice_layout,
    notice_container,
    send_unhandled_failure_notice,
    support_invite_url,
)
from ..setup_notice import PANEL_CLOSED_NO_ACCESS_TEXT

logger = logging.getLogger("AdminViews")


# -- Screen pictures ----------------------------------------------------------------
# A bot opts in per screen with a picture: a filesystem path, or a zero-argument
# callable returning a path or None. Unset (None) draws every screen exactly as
# before, byte for byte: the draw is then the same ``send(view=...)`` call it always was.
# A callable that takes one argument is handed the id of the server the screen is drawn
# in (None outside one) and may be async, so a bot can choose the picture per server
# (``resolve_picture_for``). A zero-argument callable is called exactly as before.

PictureSource = Union[str, "os.PathLike[str]", Callable[[], Optional[Union[str, "os.PathLike[str]"]]]]

# Attribute a view builder sets on a view whose screen has a picture. Absent means
# no picture, so a view built without one is untouched.
PICTURE_ATTR = "eos_screen_picture"

# Attribute ``PanelSession.register_view`` sets on a view: the session it belongs to,
# so the cog's ``_send_or_edit(interaction, layout, edit)`` draws it through that
# session's picture tracker without the session being passed along.
PANEL_SESSION_ATTR = "eos_panel_session"

# Image types Discord renders as a Thumbnail from an attachment.
PICTURE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})

# How many leading bytes ``_looks_like_an_image`` reads (a webp needs 12).
_MAGIC_LENGTH = 12


def _looks_like_an_image(head: bytes) -> bool:
    """Whether ``head`` (a file's first bytes) starts like a png, jpg, gif or webp."""
    return (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith(b"\xff\xd8\xff")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    )

# A send Discord refused because of the attached file: missing permission (403),
# too large (413, or error code 40005 "Request entity too large").
_PICTURE_REFUSED_STATUSES = frozenset({403, 413})
_PICTURE_REFUSED_CODES = frozenset({40005})

# Client errors that say nothing about the picture: an expired interaction token
# (401), a target that is gone (404, such as 10062 Unknown interaction or 10008
# Unknown message) and a rate limit (429). A plain draw would fail the same way, so
# these are raised at once, exactly as before, and the picture is not marked refused.
_NOT_ABOUT_THE_PICTURE_STATUSES = frozenset({401, 404, 429})

# Discord's cap on components in one message (nested ones included). Placing the
# picture turns one TextDisplay into a Section holding it plus the Thumbnail.
_MAX_COMPONENTS = 40

_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def set_screen_picture(view: discord.ui.LayoutView, source: Optional[PictureSource]) -> discord.ui.LayoutView:
    """Mark ``view`` as a screen showing ``source``; no-op for None. Returns ``view``."""
    if source is not None:
        setattr(view, PICTURE_ATTR, source)
    return view


def resolve_picture(source: Optional[PictureSource]) -> Optional[Path]:
    """The picture file for a ``picture`` value, or None to draw without one.

    A callable is called (an exception counts as no picture). None, an empty value,
    a file that does not exist or cannot be read, a name without a png, jpg, gif or
    webp extension, or content that does not start like one of those images (its
    first 12 bytes are read, a local read far too small to hold up the event loop)
    is no picture. Never raises: it runs on every draw.
    """
    if source is None:
        return None
    try:
        raw = source() if callable(source) else source
        if raw is None or raw == "":
            return None
        path = Path(raw)
        if path.suffix.lower() not in PICTURE_EXTENSIONS:
            logger.warning("screen picture %s is not a png, jpg, gif or webp; drawn without it", path.name)
            return None
        if not path.is_file():
            logger.warning("screen picture %s is missing; drawn without it", path.name)
            return None
        with path.open("rb") as handle:
            head = handle.read(_MAGIC_LENGTH)
        if not _looks_like_an_image(head):
            logger.warning("screen picture %s is not a png, jpg, gif or webp image; drawn without it", path.name)
            return None
        return path
    except Exception as exc:
        logger.warning("screen picture could not be resolved (%s); drawn without it", type(exc).__name__)
        return None


def picture_filename(path: Path) -> str:
    """The attachment name for ``path``: its file name with anything Discord would
    rewrite (which would break the ``attachment://`` reference) replaced by ``_``."""
    return _UNSAFE_FILENAME_CHARS.sub("_", path.name)


def can_attach_files(interaction) -> bool:
    """Whether a picture may be attached for this interaction.

    False in a DM (no server), without the interaction, or when the bot lacks Attach
    Files there (read from the interaction's ``app_permissions``). Anything that
    cannot be read counts as False, which draws the screen exactly as before.
    """
    if interaction is None or getattr(interaction, "guild_id", None) is None:
        return False
    perms = getattr(interaction, "app_permissions", None)
    return getattr(perms, "attach_files", False) is True


def _refused_for_the_picture(exc: discord.HTTPException) -> bool:
    return (
        getattr(exc, "status", None) in _PICTURE_REFUSED_STATUSES
        or getattr(exc, "code", None) in _PICTURE_REFUSED_CODES
    )


def _drawn_again_without_the_picture(exc: discord.HTTPException) -> bool:
    """Whether a draw that failed WITH the picture is sent once more without it.

    Any client error (4xx) qualifies except the ones in
    ``_NOT_ABOUT_THE_PICTURE_STATUSES``: Discord answers a 4xx before applying
    anything, and discord.py 2.7.1 marks an interaction responded only after its
    ``send_message`` / ``edit_message`` request succeeded (followups,
    ``edit_original_response`` and ``Message.edit`` keep no such state), so the
    second attempt is legal. A 5xx or any other error is not retried.
    """
    if _refused_for_the_picture(exc):
        return True
    status = getattr(exc, "status", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in _NOT_ABOUT_THE_PICTURE_STATUSES


def _place_thumbnail(view: discord.ui.LayoutView, filename: str) -> Optional[Callable[[], None]]:
    """Put the picture beside the screen's first text, as a Section accessory.

    The first text is the view's first item when it is a TextDisplay, or the first
    item of a leading Container when that is one. Returns a callable that restores
    the view exactly, or None (view untouched) when the screen has no such text or
    has no room for two more components.
    """
    children = view.children
    if not children:
        return None
    first = children[0]
    holder = None
    if isinstance(first, discord.ui.TextDisplay):
        holder, header = view, first
    elif isinstance(first, discord.ui.Container):
        inner = first.children
        if inner and isinstance(inner[0], discord.ui.TextDisplay):
            holder, header = first, inner[0]
    if holder is None:
        return None
    if view.total_children_count + 2 > _MAX_COMPONENTS:
        return None
    section = discord.ui.Section(
        discord.ui.TextDisplay(header.content),
        accessory=discord.ui.Thumbnail(media=f"attachment://{filename}"),
    )
    original = holder.children
    holder.clear_items()
    for item in [section, *original[1:]]:
        holder.add_item(item)

    def _restore() -> None:
        holder.clear_items()
        for item in original:
            holder.add_item(item)

    return _restore


def _open_picture(path: Path, filename: str) -> Optional[discord.File]:
    """A fresh ``discord.File`` (one per upload: a File cannot be sent twice), or None
    when the file cannot be opened."""
    try:
        return discord.File(path, filename=filename)
    except OSError as exc:
        logger.warning("screen picture %s could not be read (%s); drawn without it", filename, type(exc).__name__)
        return None


def _takes_the_server(source) -> bool:
    """Whether a picture callable accepts a positional argument (the server id)."""
    try:
        parameters = inspect.signature(source).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
        for p in parameters
    )


async def resolve_picture_for(source: Optional[PictureSource], interaction=None) -> Optional[Path]:
    """``resolve_picture`` for one draw: a callable that takes an argument is called with
    the interaction's server id and awaited when it answers with an awaitable. Anything
    else goes straight to ``resolve_picture``. Never raises: it runs on every draw."""
    if source is None or not callable(source) or not _takes_the_server(source):
        return resolve_picture(source)
    try:
        raw = source(getattr(interaction, "guild_id", None))
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception as exc:
        logger.warning("screen picture could not be resolved (%s); drawn without it", type(exc).__name__)
        return None
    return resolve_picture(raw)


class ScreenPicture:
    """Which picture one panel message carries, and the one way to draw on it.

    ``draw(send, view, ...)`` draws ``view`` with ``send`` (a discord.py send or edit
    method of that message). discord.py 2.7.1 sends no ``attachments`` key unless
    ``attachments=`` is passed, and Discord then keeps the message's files; passing
    ``attachments=[...]`` makes that list the message's files (``[]`` removes them).
    So, for a message already sent:

    - a screen without a picture, on a message without one: ``send(view=view)``,
      exactly as before;
    - a screen without a picture, on a message with one: ``attachments=[]``, so no
      stale picture stays on the message;
    - a screen with a picture: ``attachments=[fresh file]`` on every draw, the same
      re-upload the fleet's /help screens make on each edit. It replaces whatever was
      attached, so pictures never stack, and the thumbnail always points at a file
      sent in that very request.

    A new message (``new_message=True``) gets ``file=`` when it has a picture. A draw
    that fails WITH the picture on a client error (any 4xx: a refused file, 403, 413,
    40005, or a layout Discord rejects, such as a 400) is drawn once more without it,
    the view restored and, on a message that carries a picture, ``attachments=[]``;
    that picture is then remembered as refused: later draws of it go out without it
    at once, one request, no upload (``refused`` can be shared by the trackers of one
    panel session). An expired or deleted target (401, 404 such as 10062) or a rate
    limit (429), a 5xx and any non-HTTP error are raised as before, with no second
    attempt; if the attempt without the picture fails, that error is raised. The
    view is put back exactly as it
    was built after every draw, so drawing the same view object again places the
    picture afresh. A new message sent while this tracker's message still carries a
    picture (a handler posting a separate message) is drawn with a tracker of its
    own, so this one stays true.
    """

    def __init__(self, refused: Optional[set] = None) -> None:
        self.key: Optional[str] = None
        self.filename: Optional[str] = None
        # Pictures Discord refused (by resolved path): never sent again.
        self.refused: set = refused if refused is not None else set()

    @property
    def attached(self) -> bool:
        return self.key is not None

    def forget(self) -> None:
        self.key = None
        self.filename = None

    def clearing_kwargs(self) -> dict:
        """Extra edit arguments for a screen drawn without the tracker: ``attachments=[]``
        when the message carries a picture, else none."""
        return {"attachments": []} if self.attached else {}

    async def draw(self, send, view, *, interaction=None, new_message: bool = False, **send_kwargs):
        if new_message and self.attached:
            return await ScreenPicture(self.refused).draw(
                send, view, interaction=interaction, new_message=True, **send_kwargs,
            )
        source = getattr(view, PICTURE_ATTR, None)
        path = (
            await resolve_picture_for(source, interaction)
            if source is not None and can_attach_files(interaction) else None
        )
        if path is None or str(path) in self.refused:
            return await self._draw_plain(send, view, new_message, send_kwargs)

        key = str(path)
        filename = picture_filename(path)
        restore = _place_thumbnail(view, filename)
        if restore is None:
            return await self._draw_plain(send, view, new_message, send_kwargs)
        try:
            file = _open_picture(path, filename)
            if file is None:
                restore()
                return await self._draw_plain(send, view, new_message, send_kwargs)
            try:
                if new_message:
                    result = await send(view=view, file=file, **send_kwargs)
                else:
                    result = await send(view=view, attachments=[file], **send_kwargs)
            except discord.HTTPException as exc:
                if not _drawn_again_without_the_picture(exc):
                    raise
                self.refused.add(key)
                if _refused_for_the_picture(exc):
                    logger.info(
                        "screen drawn without picture %s: refused with it (%s/%s); not tried again",
                        filename, getattr(exc, "status", None), getattr(exc, "code", None),
                    )
                else:
                    logger.warning(
                        "screen drawn without picture %s: Discord rejected the draw with it (%s/%s); not tried again",
                        filename, getattr(exc, "status", None), getattr(exc, "code", None),
                    )
            else:
                self.key, self.filename = key, filename
                return result
            finally:
                file.close()
            restore()
            return await self._draw_plain(send, view, new_message, send_kwargs)
        finally:
            # Whatever happened, the view is left as it was built, so a later draw of
            # the same object places the picture (or draws plainly) from scratch.
            restore()

    async def _draw_plain(self, send, view, new_message: bool, send_kwargs: dict):
        if new_message:
            self.forget()
            return await send(view=view, **send_kwargs)
        if not self.attached:
            return await send(view=view, **send_kwargs)
        result = await send(view=view, attachments=[], **send_kwargs)
        self.forget()
        return result


def _build_expired_layout() -> discord.ui.LayoutView:
    """Build the session-expired LayoutView (orange notice container)."""
    expired = discord.ui.LayoutView()
    expired.add_item(notice_container(
        discord.ui.TextDisplay(
            "## Admin Panel - Session Expired\n"
            "This panel timed out after 5 minutes of inactivity.\n"
            "Use `/admin panel` to open a new session."
        ),
    ))
    return expired


def _build_closed_no_access_layout() -> discord.ui.LayoutView:
    """The notice an open panel's messages show once it was closed because its admin
    no longer has panel access (same orange notice as the expired one)."""
    closed = discord.ui.LayoutView()
    closed.add_item(notice_container(discord.ui.TextDisplay(PANEL_CLOSED_NO_ACCESS_TEXT)))
    return closed


# Every panel session that is open, so a press or form submit that finds its member no
# longer has panel access can close that member's panels (``close_panel_sessions``). A
# form submit does not pass through a view's interaction_check, so it has no session of
# its own to hand over. Weak: a session nothing else holds is simply gone.
_OPEN_SESSIONS: "weakref.WeakSet[PanelSession]" = weakref.WeakSet()


def open_panel_sessions(guild_id, user_id) -> list:
    """The open panel sessions of member ``user_id`` in server ``guild_id``."""
    if guild_id is None or user_id is None:
        return []
    return [
        session for session in list(_OPEN_SESSIONS)
        if session.guild_id == guild_id and session.admin_id == user_id
    ]


async def close_panel_sessions(guild_id, user_id, *, also=None) -> int:
    """Close every open panel of ``user_id`` in ``guild_id`` (and ``also``, a session
    the caller already holds) because that member no longer has panel access. Returns
    how many were closed. Never raises: the member has already been answered."""
    sessions = open_panel_sessions(guild_id, user_id)
    if also is not None and hasattr(also, "close_for_lost_access") and also not in sessions:
        sessions.append(also)
    for session in sessions:
        try:
            await session.close_for_lost_access()
        except Exception:
            logger.exception("Could not close an admin panel after its access was removed")
    return len(sessions)


class PanelSession:
    """Shared timeout session for the admin panel's two-message pattern.

    Manages a single asyncio timer that resets on any interaction with either
    message. When the timer fires, both messages are edited to show the
    expired notice.
    """

    def __init__(self, original_interaction: discord.Interaction, timeout: float = 300.0):
        self.original_interaction = original_interaction
        self.admin_id: int = original_interaction.user.id
        # The server the panel was opened in, so a lost-access refusal can find this
        # member's open panels there (``close_panel_sessions``).
        self.guild_id = getattr(original_interaction, "guild_id", None)
        self.msg2_message: discord.Message | None = None
        self.msg2_view: discord.ui.LayoutView | None = None
        # Most recent view passed through register_view; lets callers that
        # delegate the send (e.g. a top-level leaf via _navigate_to) still
        # hand the built view to set_msg2 for stop-on-replace hygiene.
        self.last_registered_view: discord.ui.LayoutView | None = None
        # The picture each message carries (see ScreenPicture). Message 2 gets a
        # fresh tracker whenever a new message 2 replaces it (take_msg2_picture).
        # A picture Discord refused is remembered for the whole session.
        self._refused_pictures: set = set()
        self.msg1_picture = ScreenPicture(self._refused_pictures)
        self.msg2_picture = ScreenPicture(self._refused_pictures)
        self._timeout = timeout
        self._timer_task: asyncio.Task | None = None
        _OPEN_SESSIONS.add(self)

    def register_view(self, view: discord.ui.LayoutView) -> discord.ui.LayoutView:
        """Register a view with the session.

        Disables the view's built-in timeout and hooks interaction_check
        so any component interaction resets the shared timer.

        The hooked check also re-checks, on every press, that the member pressing
        still has panel access (``auth.ensure_panel_access``): a press from a member
        who lost it is answered privately, nothing behind it runs, and the panel is
        closed.

        Returns the same view for chaining.
        """
        view.timeout = None
        self.last_registered_view = view
        setattr(view, PANEL_SESSION_ATTR, self)
        original_check = getattr(view, 'interaction_check', None)

        session = self

        async def synced_check(interaction: discord.Interaction) -> bool:
            if interaction.user.id != session.admin_id:
                try:
                    await interaction.response.send_message(
                        view=build_notice_layout(
                            "Access Denied",
                            "Only the admin who opened this panel can interact with it.",
                        ),
                        ephemeral=True,
                    )
                except discord.HTTPException:
                    pass
                return False
            # Access is checked again on every press, reads included: a member who
            # lost it keeps no live admin panel (lazy import: auth imports this module).
            from ..auth import ensure_panel_access
            if not await ensure_panel_access(interaction, session=session, where="panel press"):
                return False
            session.touch()
            if original_check and callable(original_check):
                return await discord.utils.maybe_coroutine(original_check, interaction)
            return True

        view.interaction_check = synced_check

        # An exception no handler caught would otherwise reach the member only as
        # Discord's bare "This interaction failed". When the bot has a support server
        # set, show a failure notice that points there instead. Without one, keep
        # discord.py's default on_error untouched.
        if support_invite_url():
            async def panel_on_error(interaction: discord.Interaction, error: Exception, item) -> None:
                await send_unhandled_failure_notice(
                    interaction, error, f"admin panel view item {item!r}"
                )

            view.on_error = panel_on_error
        return view

    def set_msg2(self, view: discord.ui.LayoutView, message: discord.Message) -> None:
        """Track the current Message 2 view and message object."""
        self.msg2_view = view
        self.msg2_message = message

    def clear_msg2(self) -> None:
        """Clear Message 2 tracking (on close/replace)."""
        if self.msg2_view:
            self.msg2_view.stop()
        self.msg2_view = None
        self.msg2_message = None

    def take_msg2_picture(self) -> ScreenPicture:
        """Hand over the current message 2's picture tracker and start a fresh one
        for the message 2 about to be sent (the old one still closes its own message)."""
        old = self.msg2_picture
        self.msg2_picture = ScreenPicture(self._refused_pictures)
        return old

    def touch(self) -> None:
        """Reset the shared timeout timer."""
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
        self._timer_task = asyncio.create_task(self._run_timeout())
        # In use again (a surviving message 1 press after an expiry re-opens it).
        _OPEN_SESSIONS.add(self)

    async def _run_timeout(self) -> None:
        """Wait for the timeout duration, then expire both messages."""
        try:
            await asyncio.sleep(self._timeout)
        except asyncio.CancelledError:
            return
        await self._expire()

    async def close_for_lost_access(self) -> None:
        """Close the panel now because its admin no longer has panel access.

        The same expire path an idle timeout takes, with the timer stopped first and
        the closed-for-access notice on both messages instead of the timed-out one."""
        task = self._timer_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._timer_task = None
        await self._expire(build_layout=_build_closed_no_access_layout)

    async def _expire(self, build_layout: Callable[[], discord.ui.LayoutView] = _build_expired_layout) -> None:
        """Edit both messages to show the expired notice and stop views.

        ``build_layout`` builds the notice each message is left showing (the idle
        timeout's by default)."""
        _OPEN_SESSIONS.discard(self)
        expired_msg1 = build_layout()
        try:
            # The expired notice has no picture, so a picture on the message is removed.
            await self.msg1_picture.draw(self.original_interaction.edit_original_response, expired_msg1)
        except Exception:
            pass  # Interaction may have expired or message deleted

        if self.msg2_message is not None:
            try:
                await self.msg2_picture.draw(self.msg2_message.edit, build_layout())
            except Exception:
                pass  # Message may have been deleted

        if self.msg2_view:
            self.msg2_view.stop()
        self.msg2_view = None
        self.msg2_message = None
