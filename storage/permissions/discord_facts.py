# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""The bot side: ``Facts`` from the discord.py cache, and the runtime guard.

With ``guard.py`` (which builds on it), the only module of ``permissions`` that imports
discord. ``permissions/__init__.py`` imports neither, so a dashboard can import the package
without discord.py; a bot imports them directly::

    from storage.permissions.discord_facts import GuildFacts, run_guarded

``run_guarded`` wraps one elevated Discord call (create a channel, add a role, kick): it
checks first and skips the call when a permission is missing, catches ``Forbidden``,
records an incident either way, and clears the incident when the call works.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

import discord

from ..log import get_logger
from .evaluate import RoleFacts, Verdict, declared_permissions, evaluate_action
from .manifest import Manifest

logger = get_logger("PermissionGuard")

#: The incident text when Discord refused a call and a re-check finds nothing missing.
FORBIDDEN_TEXT = (
    "Discord refused the bot's last attempt. It is probably missing one of the "
    "permissions listed."
)


def _as_int(raw: Any) -> Optional[int]:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def role_facts(role: Any) -> RoleFacts:
    """A discord.py ``Role`` as ``RoleFacts`` (its own permission bits, not resolved)."""
    is_default = getattr(role, "is_default", None)
    return RoleFacts(
        id=str(role.id),
        name=str(getattr(role, "name", "")),
        position=int(getattr(role, "position", 0)),
        managed=bool(getattr(role, "managed", False)),
        is_default=bool(is_default()) if callable(is_default) else False,
        mentionable=bool(getattr(role, "mentionable", False)),
        permissions=int(getattr(getattr(role, "permissions", None), "value", 0) or 0),
    )


class GuildFacts:
    """``Facts`` read from one ``discord.Guild``'s cache. Reads happen on each call, so a
    long-lived object sees permission changes; build one per check to be sure."""

    def __init__(self, guild: Any):
        self._guild = guild
        self.guild_id = str(guild.id)

    def _me(self) -> Any:
        return getattr(self._guild, "me", None)

    def server_perms(self) -> Optional[int]:
        me = self._me()
        perms = getattr(me, "guild_permissions", None) if me is not None else None
        return int(perms.value) if perms is not None else None

    def _channel(self, channel_id: Any) -> Any:
        cid = _as_int(channel_id)
        if cid is None:
            return None
        getter = getattr(self._guild, "get_channel_or_thread", None) or self._guild.get_channel
        return getter(cid)

    def channel_perms(self, channel_id: str) -> Optional[int]:
        channel = self._channel(channel_id)
        me = self._me()
        if channel is None or me is None:
            return None
        return int(channel.permissions_for(me).value)

    def channel_known(self, channel_id: str) -> Optional[bool]:
        if self._channel(channel_id) is not None:
            return True
        return None if getattr(self._guild, "unavailable", False) else False

    def role(self, role_id: str) -> Optional[RoleFacts]:
        rid = _as_int(role_id)
        role = self._guild.get_role(rid) if rid is not None else None
        return role_facts(role) if role is not None else None

    def role_list_known(self) -> bool:
        return not getattr(self._guild, "unavailable", False)

    def bot_top_role(self) -> Optional[RoleFacts]:
        me = self._me()
        top = getattr(me, "top_role", None) if me is not None else None
        return role_facts(top) if top is not None else None

    def bot_top_position(self) -> Optional[int]:
        top = self.bot_top_role()
        return top.position if top is not None else None

    def self_role_perms(self) -> Optional[int]:
        """The bot's managed role's bits; 0 when it holds none, None when not known.

        discord.py's ``Guild.self_role`` searches the server's full role cache (every role
        arrives with the server), so None there on an available server means the bot was
        installed without a managed role (permissions 0, the top.gg install): a grant link
        then creates that role with only what it requests, which takes nothing away. On an
        unavailable server the cache cannot be trusted, so it is unknown (no link)."""
        role = getattr(self._guild, "self_role", None)
        if role is not None:
            return int(role.permissions.value)
        return 0 if self.role_list_known() else None


def incident_server_scope(verdict: Verdict) -> bool:
    """Whether a refusal ``verdict`` is fixable by a server-wide grant alone (2026-12-21,
    owner ruling): True only when it has problems and every one of them is about
    permissions the bot lacks SERVER-WIDE (every name it names is in its ``grant``). A
    channel overwrite, a role above the bot, a managed or dangerous role, or a problem
    naming nothing is not. Stored on the incident as ``server_scope``; the panel may close
    an incident by the server-wide re-check only when it is True."""
    problems = verdict.problems
    return bool(problems) and all(
        p.missing and set(p.missing) <= set(p.grant) for p in problems
    )


def incident_target(manifest: Any, feature_key: str, target: Any = None,
                    role: Any = None) -> Optional[str]:
    """The target an incident of ``feature_key`` is kept under (2026-12-21), or None for
    the feature's one record.

    Only a ``per_target`` feature (``Feature.per_target``) has targets: ``target`` when
    given, else the ``role`` the call acts on (an object or an id), as text. For a feature
    whose targets are the bot's own things (``Feature.target_kind`` "custom", 2026-12-29)
    only ``target`` counts: a role is not one of them. Any other feature answers None
    whatever is passed, so its records are keyed exactly as before. Never raises (an
    unreadable manifest is None)."""
    try:
        if manifest is None or not manifest.is_per_target(feature_key):
            return None
        if manifest.has_custom_targets(feature_key):
            role = None
    except Exception:
        return None
    aim = target if target is not None else role
    if aim is None:
        return None
    text = str(getattr(aim, "id", aim)).strip()
    return text or None


def _with_target(target: Optional[str]) -> dict:
    """The ``target=`` keyword for a store call, empty for no target, so a store call
    without a target is made exactly as before targets existed."""
    return {} if target is None else {"target": target}


def record_server(guild: Any, record_guild: Any = None) -> tuple[Any, dict]:
    """Where an incident of a call made in ``guild`` is kept (2026-12-29): the id of the
    record server and the ``failed_in=`` keyword of its ``record`` call.

    Without ``record_guild`` that is ``guild`` and no keyword, so every store call is made
    exactly as before. With it (a guild object or an id), its id, and ``failed_in`` naming
    ``guild``, even when both are the same server: the store then takes an earlier
    failure's mark off. An id that is no server ("") is passed on as it is and the store
    refuses it; it is never replaced by ``guild``, whose admins must not be shown another
    server's record."""
    if record_guild is None:
        return guild.id, {}
    return getattr(record_guild, "id", record_guild), {"failed_in": guild.id}


def _typed(name: Any) -> str:
    """A name members can write, as it was typed: no bold, no mention and no link hidden
    behind words. ``escape_markdown`` leaves a second ``[words](address)`` as a link, and
    the name may come from another server."""
    return re.sub(r"([\\_*~|`\[<])", r"\\\1", str(name))


def incident_text(text: str, guild: Any, record_id: Any, channel: Any = None) -> str:
    """``text`` as an admin of the record server reads it (2026-12-29).

    Unchanged when the call was made in that same server. Otherwise the reader may not be
    in ``guild``: a ``<#id>`` mention of its channel would not render for them, and "Server
    Settings" would read as their own. So the text starts with the server (and the channel
    the call acted on) by name, and names the channel instead of mentioning it. ``channel``
    is the call's (an object or an id); a name that cannot be read is left out, and the
    mention then becomes the channel's id."""
    if str(record_id).strip() == str(guild.id):
        return text
    channel_id = getattr(channel, "id", channel)
    named = None
    if channel_id is not None:
        name = getattr(channel, "name", None)
        if not name:
            try:
                name = getattr(GuildFacts(guild)._channel(channel_id), "name", None)
            except Exception:
                name = None
        named = f"**#{_typed(name)}**" if name else None
        text = text.replace(f"<#{channel_id}>", named or f"the channel `{channel_id}`")
    server = getattr(guild, "name", None)
    place = f"in {named} of another server" if named else "in another server"
    if server:
        place = f"{place}, **{_typed(server)}**"
    return f"This happened {place}, so it has to be fixed there.\n\n{text}"


@dataclass(frozen=True)
class GuardResult:
    """What ``run_guarded`` did.

    ``ok``: the action ran and returned ``result``. Otherwise ``refused`` is why: the
    pre-check found a problem (``verdict`` carries it; the action was not called) or Discord
    answered ``Forbidden`` (``forbidden`` True; ``verdict`` is the re-check afterwards,
    which may find nothing). ``missing`` is what the incident recorded.
    """

    ok: bool
    result: Any = None
    verdict: Verdict = Verdict()
    forbidden: bool = False
    missing: tuple[str, ...] = ()

    @property
    def refused(self) -> bool:
        return not self.ok


async def run_guarded(incidents: Any, manifest: Manifest, guild: Any, feature_key: str,
                      action: Callable[[], Awaitable[Any]], *, channel: Any = None,
                      role: Any = None, role_use: str = "assign", where: str = "",
                      channel_setting: Optional[str] = None,
                      clear_on_success: bool = True, target: Any = None,
                      record_guild: Any = None) -> GuardResult:
    """Run one elevated Discord call for ``feature_key`` under the permission guard.

    Inputs:
        incidents:  a ``PermissionIncidents`` (or None: nothing is recorded or cleared).
        manifest:   the bot's manifest.
        guild:      the ``discord.Guild`` the call acts in.
        action:     a zero-argument coroutine function making the call.
        channel / role: the channel and role the call acts on (objects or ids), checked
                    against the feature's channel need (``channel_setting``, else its
                    first) and as a role used for ``role_use``.
        where:      a short note of the call site, stored on the incident.
        clear_on_success: True (the default) clears the feature's incident when the call
                    succeeds. False leaves it alone: for one action made on SEVERAL targets
                    (every saved channel, say), where one target's success must not clear the
                    incident another target recorded. The caller then clears it once
                    (``incidents.clear(guild.id, feature_key)``), only after every target
                    succeeded. A refusal is recorded either way. With
                    ``role_use="remove"`` (2026-12-21, B2) a refused removal's record
                    carries ``removal_of`` (the role's id), and a removal that works with
                    ``clear_on_success=False`` still closes a record a refused removal of
                    the SAME role opened (``clear(..., removal_of=)``), never another one.
        target:     (2026-12-21) for a ``per_target`` feature, the target the incident
                    is kept under (``incident_target``: this, else the ``role``); its
                    record, and only its record, is written and cleared. Ignored for
                    every other feature.
        record_guild: (2026-12-29; default None: ``guild``, as before) the server the
                    incident is recorded and cleared under, a guild object or an id, for a
                    call made in ``guild`` on behalf of another server (a message forwarded
                    to a channel elsewhere: the server that owns the rule). ``guild`` alone
                    is checked. The record then carries ``failed_in`` (``record_server``),
                    so no re-check of the record server closes it, and its text names the
                    other server and channel (``incident_text``). Pass it on every call of
                    such a feature, a same-server one too.

    Pre-check problem: the incident is recorded with the verdict's names and text, and
    ``action`` is NOT called. A pre-check whose problems are ALL "unknown" (the roles, the
    server permissions or the hierarchy could not be read) also skips the call but records
    nothing: it is not a missing permission. Discord ``Forbidden``: the incident is
    recorded with the names and text a re-check finds, or, when it finds nothing, the
    feature's declared server and channel permissions (plus Manage Roles for a call given
    a ``role``, 2026-12-21) and ``FORBIDDEN_TEXT``. Every record carries ``server_scope``
    (``incident_server_scope``; False for a refusal the re-check cannot explain). Success: the
    incident is cleared (unless ``clear_on_success`` is False) and the result returned.
    Any other exception propagates unchanged (no record, no clear).
    """
    channel_id = getattr(channel, "id", channel)
    role_id = getattr(role, "id", role)
    keyed = _with_target(incident_target(manifest, feature_key, target, role_id))
    # A removal's record names the role it was taking away (2026-12-21, B2), so a later
    # successful removal of that role can close it, and only it.
    removing = removal_keyword(role_use, role_id)
    record_id, origin = record_server(guild, record_guild)

    def _check() -> Verdict:
        return evaluate_action(manifest, feature_key, GuildFacts(guild), channel_id=channel_id,
                               channel_setting=channel_setting, role_id=role_id, role_use=role_use)

    verdict = _check()
    if not verdict.ok:
        if all(p.scope == "unknown" for p in verdict.problems):
            # Could not read the roles, the server permissions or the hierarchy: not a
            # missing permission, and an incident would name nothing. Skip, record nothing.
            logger.info(f"Guarded call skipped, permissions could not be read "
                        f"guild={guild.id} feature={feature_key} where={where or '-'}")
            return GuardResult(ok=False, verdict=verdict)
        missing = tuple(verdict.missing())
        if incidents is not None:
            await incidents.record(record_id, feature_key, missing, where,
                                   text=incident_text(verdict.text(), guild, record_id, channel),
                                   server_scope=incident_server_scope(verdict), **keyed,
                                   **removing, **origin)
        return GuardResult(ok=False, verdict=verdict, missing=missing)

    try:
        result = await action()
    except discord.Forbidden:
        after = _check()
        missing = tuple(after.missing())
        text = after.text()
        if not missing and after.ok:
            # Only when the re-check finds nothing wrong: an unexplained refusal names what
            # the feature declares. A problem no permission fixes (a role above the bot, a
            # managed role) keeps naming nothing, so a re-check never closes it.
            missing = tuple(declared_permissions(manifest, feature_key, channel_setting=channel_setting,
                                                 role_call=role_id is not None))
        if after.ok:
            text = FORBIDDEN_TEXT
        logger.info(f"Discord refused a guarded call guild={guild.id} feature={feature_key} "
                    f"where={where or '-'}")
        if incidents is not None:
            # A refusal the re-check cannot explain is not known to be server-wide.
            await incidents.record(record_id, feature_key, missing, where,
                                   text=incident_text(text, guild, record_id, channel),
                                   server_scope=(not after.ok) and incident_server_scope(after),
                                   **keyed, **removing, **origin)
        return GuardResult(ok=False, verdict=after, forbidden=True, missing=missing)

    if incidents is not None:
        if clear_on_success:
            await incidents.clear(record_id, feature_key, **keyed)
        elif removing:
            # A removal that worked closes only what a refused removal of the same role
            # opened (2026-12-21, B2); an add's incident stays (owner ruling).
            await incidents.clear(record_id, feature_key, **keyed, **removing)
    return GuardResult(ok=True, result=result, verdict=verdict)


def removal_keyword(role_use: str, role: Any) -> dict:
    """The ``removal_of=`` keyword for a store call about a role REMOVAL (2026-12-21):
    the role's id as text; empty for any other call, so the store call is made exactly
    as before."""
    if role_use != "remove" or role is None:
        return {}
    text = str(getattr(role, "id", role)).strip()
    return {"removal_of": text} if text else {}
