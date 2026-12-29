# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""A bot's permission manifest: what each feature needs (plain data, no discord import).

Each bot declares one ``Manifest`` in its storage seam (``storage/settings/permissions.py``
as ``MANIFEST``; the documented template is ``EmpireSystems/Settings/storage/
permissions_reference.py``). It names the install permissions and, per feature, the
server-wide permissions, the permissions needed in each stored channel, and how each stored
role is used. Stored settings are named by their DOTTED PATH in the guild config document
(``counting.channel_ids``), the same paths the dashboard writes, so the panel, the bot and
the dashboard all read one declaration.

Nothing here touches Discord or MongoDB. ``evaluate.py`` reads a manifest against facts
about one server; ``Manifest.validate()`` is the guard a bot's test runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Literal, Mapping, Optional

from .bits import BASELINE, bits_of, is_known

IdsMode = Literal["value", "keys", "values"]
RoleUse = Literal["assign", "ping", "grant_access"]
TargetKind = Literal["discord", "custom"]

ID_MODES: frozenset[str] = frozenset({"value", "keys", "values"})
ROLE_USES: frozenset[str] = frozenset({"assign", "ping", "grant_access"})
#: What a ``per_target`` feature's targets are (``Feature.target_kind``).
TARGET_KINDS: frozenset[str] = frozenset({"discord", "custom"})

#: The stored values that mean "on" by default.
DEFAULT_ON: tuple = (True, "true", "on", 1)


class ManifestError(ValueError):
    """A manifest that cannot be evaluated: an unknown permission, an install permission
    outside the baseline, a ``requires`` that does not resolve or cycles, a duplicate key."""


@dataclass(frozen=True)
class Switch:
    """A stored setting that turns a feature on.

    ``path`` is the dotted path into the guild config document. The switch is on when the
    stored value is in ``on``. A one-element list or tuple (how an on/off option select
    stores its pick) is read as its element.
    """

    path: str
    on: tuple = DEFAULT_ON

    def is_on(self, value: Any) -> bool:
        if isinstance(value, (list, tuple)) and len(value) == 1:
            value = value[0]
        try:
            return value in self.on
        except Exception:
            return False


#: The placeholders a ``Refusal`` text may use (``str.format`` fields).
REFUSAL_FIELDS: frozenset[str] = frozenset({"channel", "permissions", "feature"})


@dataclass(frozen=True)
class Refusal:
    """A need's own words for a refused picker save (2026-12-21, owner ruling: one engine
    with responses per setting, per permission and per bot, instead of a bot-owned check).

    Set on a ``ChannelNeed`` as ``refusal``. Only ``evaluate_setting`` (a picker save, in
    the panel and the dashboard) reads it; ``evaluate``, ``evaluate_switch_on`` and the
    runtime guard keep the standard text, so a switch going on still says "The bot is
    missing permissions in <#channel>".

    ``text`` is a ``str.format`` template with ``{channel}`` (the channel mention,
    ``<#id>``), ``{permissions}`` (the missing permissions in bold, in the channel
    settings' wording, comma separated) and ``{feature}`` (the feature's label). Write a
    literal brace as ``{{`` or ``}}``. ``title`` is the notice title a panel shows for it
    ("" keeps the caller's own title).

    Said last, beside every other problem (owner ruling 2026-12-21, "list both"): a save
    whose setting has other problems shows those first and then the declared refusal,
    which is the order the older bot-owned checks had (their declared permissions first,
    the conditional need after); a permission another paragraph already names for the
    same channel is left out of it. The problem keeps the need's missing names, so the
    Grant permissions link covers it when the bot lacks them server-wide.
    """

    text: str
    title: str = ""


@dataclass(frozen=True)
class ChannelNeed:
    """The channel(s) stored at ``setting`` need ``perms``; ``optional`` are warned about,
    never refused.

    ``ids`` says where the ids sit in the stored value: ``value`` (one id or a list of
    ids), ``keys`` (a dict keyed by channel id) or ``values`` (a dict whose values are
    channel ids, or lists of them). ``label`` names the setting for an admin.
    ``refusal`` (2026-12-21, default None: the standard text) words a picker save refused
    for ``perms`` in this need's own way (``Refusal``).
    """

    setting: str
    perms: tuple[str, ...]
    optional: tuple[str, ...] = ()
    ids: IdsMode = "value"
    label: str = ""
    refusal: Optional[Refusal] = None


#: The placeholders a ``Required`` text may use (``str.format`` fields).
REQUIRED_FIELDS: frozenset[str] = frozenset({"feature", "label"})


@dataclass(frozen=True)
class Required:
    """A setting a switch needs before it may go ON (2026-12-21, owner ruling: an
    admin picks or creates the role a feature hands out, the bot never creates it, and
    the refusal is the engine's, declared once, so the panel and the dashboard say the
    same thing).

    Set on a ``Feature`` as ``required``. ``setting`` is the dotted path that must hold
    an id (read with ``ids``, as a channel or role need reads it); ``label`` names it
    for an admin (the panel node's label); ``switches`` are the feature's ``when``
    switch paths whose going on (off to on, in one save) is refused while ``setting``
    is unset. A switch already on, or another switch of the feature going on, is never
    refused by it (``evaluate_required``).

    ``text`` is a ``str.format`` template with ``{feature}`` (the feature's label) and
    ``{label}``; "" uses the engine's ``evaluate.REQUIRED_TEXT``. Write a literal brace
    as ``{{`` or ``}}``.

    ``clear_turns_off`` (2026-12-21, owner ruling "clear it and turn the system off";
    default False, the older behaviour): clearing ``setting`` while one of ``switches``
    is on (stored on, and left on by the same save) also switches that switch off, in
    the same save, and the admin is told (``evaluate.required_clears``,
    ``REQUIRED_CLEARED_TEXT``). The panel does it after a picker's Clear, a dashboard
    through ``required_clear_patch``. Without it a Clear leaves the switch as it is.
    """

    setting: str
    label: str
    switches: tuple[str, ...]
    ids: IdsMode = "value"
    text: str = ""
    clear_turns_off: bool = False


@dataclass(frozen=True)
class Pending:
    """Something a switched-on feature still waits for (2026-12-22, round E1, owner ruling
    "the bot ignores settings that are not set"): a feature switches on needing only what is
    server-wide, and while it is on with none of ``settings`` holding a value it does
    nothing, so the page says so in plain words (``evaluate.evaluate_pending``).

    Set on a ``Feature`` as ``pending``. ``settings`` are dotted paths; the note applies
    while EVERY one of them is unset, so "a review channel or a reviewer role" is one
    ``Pending`` naming both. With ``ids="value"`` (the default) a setting is set when it
    holds a value (``has_value``: an id, a text or an option alike, round E3, 2026-12-22);
    with "keys" or "values" when that side of its mapping holds an id. ``text``
    is what the admin reads, ``**bold**`` allowed (a dashboard drops the marks). Never a
    refusal: nothing is ever refused for it.
    """

    settings: tuple[str, ...]
    text: str
    ids: IdsMode = "value"


#: The words a locked setting is refused with (``SettingsLock.text``): ``{label}`` is the
#: lock's label (the feature's master switch as the admin knows it).
LOCKED_TEXT = "Switch {label} on first to change its settings."


@dataclass(frozen=True)
class SettingsLock:
    """Settings that cannot be changed while a feature's master switch is off (2026-12-22,
    round E1, owner ruling "to edit a feature's settings, that feature needs to be on
    first").

    Set on a ``Manifest`` as ``locks``. ``switch`` is the master switch's dotted path (a
    ``when`` switch of some feature); ``label`` names it for an admin ("New Members
    Processing"); ``settings`` are dotted paths, each covering itself and everything under
    it (``drops.tracker_channels`` covers ``drops.tracker_channels.prime``). A save that
    leaves ``switch`` off (keeps it off, or switches it off) may not set or change a
    covered setting (``evaluate.evaluate_locks``), but it may always take one back: a
    sub-switch saved off, a setting cleared, entries removed (round E3, 2026-12-22, "no
    dead ends", ``evaluate.is_reduction``). Switching the master switch itself is always
    possible, and a save that leaves it on may change its settings freely. ``text``
    overrides ``LOCKED_TEXT`` (same ``{label}`` field).

    Validation (round E3) refuses what the engine could not honour everywhere: a setting
    that is a whole config section (no dot; a dashboard judges dotted settings only), and
    a setting two locks cover (only one lock can answer for a setting).
    """

    switch: str
    label: str
    settings: tuple[str, ...]
    text: str = ""

    def covers(self, path: str) -> bool:
        """True when ``path`` is one of ``settings`` or sits under one. Never the switch."""
        if not path or path == self.switch:
            return False
        return any(path == s or path.startswith(s + ".") for s in self.settings)

    def message(self, *, bold: bool = True) -> str:
        """What the admin is told: the label in bold for the panel, plain for a page."""
        mark = "**" if bold else ""
        return (self.text or LOCKED_TEXT).format(label=f"{mark}{self.label}{mark}")


@dataclass(frozen=True)
class RoleNeed:
    """The role(s) stored at ``setting`` and how the bot uses them.

    - ``assign``: the bot gives the role to members. Needs Manage Roles, a role below the
      bot's top role, not @everyone, not integration-managed, not dangerous.
    - ``ping``: the bot mentions the role. Without Mention Everyone the role must be
      mentionable, or the ping is silently dropped (a warning, never a refusal).
    - ``grant_access``: holding the role grants access to something (panel access). Never
      @everyone, never integration-managed.
    """

    setting: str
    use: RoleUse
    label: str = ""
    ids: IdsMode = "value"


@dataclass(frozen=True)
class Feature:
    """One feature's needs.

    ``when``: every switch must be on for the needs to apply (empty = always applies).
    ``server``: server-wide permissions it needs; ``optional_server`` are warned about.
    ``channels`` / ``roles``: needs on stored channels and roles.
    ``requires``: keys of other features whose needs also apply while this one does (a
    shared channel configuration, a nested role menu). Their own ``when`` is not consulted:
    this feature being on is what makes them needed.

    Switches and incidents (2026-12-21, owner rulings; every default keeps the older
    behaviour):

    - ``rechecked_by``: switch paths that are NOT in ``when`` but whose going on starts
      this feature's work, so switching one on re-checks the feature
      (``Manifest.switch_check_features``). TheCodex's Thread Auto-Create re-checks the
      Announcement Channel without gating the page's note on it.
    - ``runtime_only``: only the runtime guard checks this feature. No switch going on
      checks it (``switch_check_features``) and no picker save of another feature's
      setting does (``evaluate_setting``), for a need the manifest cannot express exactly
      (a need that applies only while a setting is left empty), or for an OPTIONAL
      action with its own incident that must never refuse a save (TheHost's Uno Voice
      Channel, 2026-12-21, R4: Connect and Speak stay warnings on Uno itself).
    - ``cleared_by``: settings whose change closes this feature's runtime incident, beside
      the role settings its own ``RoleNeed``s read (``Manifest.incidents_cleared_by_role``).
    - ``keep_incident_when_off``: switching the feature off does NOT close its incident
      (``Manifest.incidents_cleared_by_switch``), for a runtime action the switch itself
      drives on Disable too (TheHost's Counting Channel Lock and the counting roles).
    - ``per_target`` (2026-12-21, owner ruling "notice per role"): the runtime incident
      is kept per TARGET, the role a guarded call acts on, instead of one per feature:
      one record per (server, feature, target), a success closes only its own target's
      record, and the panel shows each open target on its own. For a feature handing
      out roles that live in uploaded content rather than in settings (TheCodex's Info
      Board and Guide role buttons), where one role working says nothing about another.
    - ``target_kind`` (2026-12-29; default "discord", the behaviour above: a target is the
      id of a role or channel). "custom", only with ``per_target``: the targets are the
      bot's OWN things, such as a forwarding rule, each named by any non-empty text id (a
      UUID). A call names its target with ``target=`` (the ``role`` it acts on is never
      taken for one); no reader looks the id up among the server's roles and channels, so
      such a record is never closed because no role or channel has that id; and the name an
      admin reads comes from the bot (the admin binding ``PERMISSION_TARGET_NAMES``, the
      dashboard's ``make_permission_router(target_names=)``). ``PERMISSION_TARGETS`` and
      ``clear_targets_except`` close the record of a target the bot no longer has.
    - ``required`` (2026-12-21): settings a switch needs before it may go on
      (``Required``), refused by ``evaluate_required``.
    - ``checked_by_switch`` (2026-12-21, default True: the older behaviour): False keeps
      the feature out of ``Manifest.switch_check_features``, so no switch going on
      checks it, while a picker save of a setting it reads still counts it (unlike
      ``runtime_only``). For a feature its switch's own check has never covered:
      TheHost's Counting Channel Lock and counting role features (the Counting
      toggle's own lock and unlock and the role changes run under the runtime guard)
      and its House Panel (posting the panel is a separate panel action), so the
      dashboard reading ``switch_check_features`` checks exactly what each panel
      toggle checks.
    - ``recheck_closes`` (2026-12-21, owner ruling R3; default True: the older
      behaviour): False means a panel page's re-check never closes the feature's
      incident, even once the bot holds what it names, for a one-shot action nothing
      runs again on its own until the runtime succeeds (TheHost's Game Channel Cleanup,
      whose stuck channel only the startup sweep removes). A feature with a retry (the
      admin binding ``PERMISSION_RETRIES``) is closed only when that retry worked,
      whatever this says.
    - ``pending`` (2026-12-22, round E1; default empty: nothing is said): what the
      feature still waits for while it is on (``Pending``, ``evaluate.evaluate_pending``).
    - ``on_while_set`` (2026-12-22, round E2, owner ruling "settings within a feature have
      no on or off: to use a setting the admin sets it, to stop it the admin clears it";
      default empty: ``when`` alone decides, the older behaviour): dotted setting paths, of
      which at least one must hold a value (``has_value``) for the feature to be on, beside
      its ``when`` switches. For a feature that has no switch of its own and runs exactly
      while its channel or role is set (TheCodex's Greeting Messages and Whitelist). It is
      not a switch: it is never a ``when`` path, nothing switches it, readiness does not
      judge it, and clearing it closes incidents only as a changed channel or role does.
      Everything that asks ``is_on`` follows it: an off feature needs nothing
      (``evaluate``), its page closes its incident, and a dashboard skips it.

    The feature's OWN switch is the last of ``when`` (a sub-feature's comes after its
    parent's): ``evaluate.evaluate_switch_ready`` judges that switch with the earlier ones
    on, so a sub-switch is judged on its own needs while its master switch is off.
    """

    key: str
    label: str
    when: tuple[Switch, ...] = ()
    server: tuple[str, ...] = ()
    optional_server: tuple[str, ...] = ()
    channels: tuple[ChannelNeed, ...] = ()
    roles: tuple[RoleNeed, ...] = ()
    requires: tuple[str, ...] = ()
    rechecked_by: tuple[str, ...] = ()
    runtime_only: bool = False
    cleared_by: tuple[str, ...] = ()
    keep_incident_when_off: bool = False
    per_target: bool = False
    required: tuple[Required, ...] = ()
    checked_by_switch: bool = True
    recheck_closes: bool = True
    pending: tuple[Pending, ...] = ()
    on_while_set: tuple[str, ...] = ()
    target_kind: TargetKind = "discord"

    def is_on(self, values: Mapping[str, Any]) -> bool:
        """True when every ``when`` switch is on in ``values`` (always, without switches)
        and, for a feature declaring ``on_while_set`` (2026-12-22), at least one of those
        settings holds a value (``has_value``)."""
        if not all(switch.is_on(values.get(switch.path)) for switch in self.when):
            return False
        if self.on_while_set:
            return any(has_value(values.get(path)) for path in self.on_while_set)
        return True

    def settings(self) -> list[str]:
        """The dotted paths this feature reads (its switches, channels, roles,
        ``required`` settings, 2026-12-22 ``pending`` settings and ``on_while_set``
        settings), in declaration order, without duplicates. Not the required features'
        paths."""
        paths = [s.path for s in self.when]
        paths += [c.setting for c in self.channels]
        paths += [r.setting for r in self.roles]
        paths += [r.setting for r in self.required]
        paths += [p for item in self.pending for p in item.settings]
        paths += list(self.on_while_set)
        return list(dict.fromkeys(paths))


@dataclass(frozen=True)
class Manifest:
    """A bot's install permissions and its features.

    ``features`` may be given as a mapping keyed by feature key or as an iterable of
    ``Feature``; either way it is stored as a read-only mapping. Two features with one key
    in an iterable raise ``ManifestError`` at construction.

    ``locks`` (2026-12-22, round E1; default empty: nothing is ever locked): the
    ``SettingsLock`` declarations, settings that cannot change while a master switch is off.

    ``saved_never_blocks`` (2026-12-23, round F2, owner ruling "a saved setting should never
    prevent enabling of a feature"; default False: switches are judged as before): when
    True, judging a switch going on (``evaluate_switch_ready``, so readiness, the press
    through ``evaluate_switch_path_on``, and ``evaluate_switch_on``) leaves out every
    problem a SAVED setting causes, exactly what ``switch_ready_causes`` would name: a set
    channel or role, a sub-switch saved on, an ``on_while_set`` setting. Only the switch's
    own needs (its feature's server permissions, a sub-switch's own needs when it is the
    one going on) still hold it back. The problems a saved setting has are then the
    feature's to show on its page once it is on. A picker save (``evaluate_setting``) is
    unchanged.
    """

    install: frozenset[str]
    features: Mapping[str, Feature] = field(default_factory=dict)
    locks: tuple[SettingsLock, ...] = ()
    saved_never_blocks: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "install", frozenset(self.install))
        object.__setattr__(self, "locks", tuple(self.locks))
        features = self.features
        if isinstance(features, Mapping):
            built = dict(features)
        else:
            built = {}
            for feature in features:
                if feature.key in built:
                    raise ManifestError(f"duplicate feature key: {feature.key!r}")
                built[feature.key] = feature
        object.__setattr__(self, "features", MappingProxyType(built))
        object.__setattr__(self, "_validated", False)

    # -- validation ---------------------------------------------------------------------

    def validate(self) -> "Manifest":
        """Raise ``ManifestError`` on anything that cannot be evaluated; return self.

        Checks: every permission name is one Discord knows; every install permission is in
        ``BASELINE`` (by bit, so an alias of a baseline name passes); each feature is filed
        under its own key; every ``requires`` names a feature and no chain of them cycles;
        every ``ids`` mode and role ``use`` is one this engine reads; no setting path is
        empty.
        """
        problems: list[str] = []

        unknown_install = sorted(n for n in self.install if not is_known(n))
        if unknown_install:
            problems.append(f"install: unknown permission(s) {unknown_install}")
        else:
            outside = sorted(n for n in self.install if bits_of([n]) & ~bits_of(BASELINE))
            if outside:
                problems.append(f"install: outside the top.gg baseline {outside}")

        for key, feature in self.features.items():
            if not isinstance(feature, Feature):
                problems.append(f"{key!r}: not a Feature")
                continue
            if feature.key != key:
                problems.append(f"{key!r}: filed under another key than its own ({feature.key!r})")
            where = f"feature {key!r}"
            problems += _unknown(where + " server", feature.server)
            problems += _unknown(where + " optional_server", feature.optional_server)
            for switch in feature.when:
                if not isinstance(switch, Switch) or not switch.path:
                    problems.append(f"{where}: a switch with no path")
            for need in feature.channels:
                problems += _unknown(f"{where} channel {need.setting!r}", need.perms)
                problems += _unknown(f"{where} channel {need.setting!r} optional", need.optional)
                if not need.setting:
                    problems.append(f"{where}: a channel need with no setting")
                if need.ids not in ID_MODES:
                    problems.append(f"{where} channel {need.setting!r}: unknown ids mode {need.ids!r}")
                if need.refusal is not None:
                    problems += _refusal_problems(f"{where} channel {need.setting!r}", need.refusal)
            for name, paths in (("rechecked_by", feature.rechecked_by),
                                ("cleared_by", feature.cleared_by)):
                if isinstance(paths, str):
                    problems.append(f"{where} {name}: must be a tuple of paths, not the string {paths!r}")
                elif any(not isinstance(p, str) or not p for p in paths):
                    problems.append(f"{where} {name}: an empty or non-text path")
            if not isinstance(feature.per_target, bool):
                problems.append(f"{where}: per_target must be True or False")
            if feature.target_kind not in TARGET_KINDS:
                problems.append(f"{where}: unknown target_kind {feature.target_kind!r}")
            elif feature.target_kind == "custom" and feature.per_target is not True:
                problems.append(f"{where}: target_kind 'custom' needs per_target=True")
            if not isinstance(feature.checked_by_switch, bool):
                problems.append(f"{where}: checked_by_switch must be True or False")
            if not isinstance(feature.recheck_closes, bool):
                problems.append(f"{where}: recheck_closes must be True or False")
            problems += _required_problems(where, feature)
            problems += _pending_problems(where, feature)
            if isinstance(feature.on_while_set, str):
                problems.append(f"{where} on_while_set: must be a tuple of paths, not the string "
                                f"{feature.on_while_set!r}")
            elif any(not isinstance(p, str) or not p for p in feature.on_while_set):
                problems.append(f"{where} on_while_set: an empty or non-text path")
            for need in feature.roles:
                if not need.setting:
                    problems.append(f"{where}: a role need with no setting")
                if need.use not in ROLE_USES:
                    problems.append(f"{where} role {need.setting!r}: unknown use {need.use!r}")
                if need.ids not in ID_MODES:
                    problems.append(f"{where} role {need.setting!r}: unknown ids mode {need.ids!r}")
            for other in feature.requires:
                if other not in self.features:
                    problems.append(f"{where}: requires unknown feature {other!r}")

        problems += self._lock_problems()

        if not problems:
            cycle = self._find_cycle()
            if cycle:
                problems.append("requires cycle: " + " -> ".join(cycle))

        if problems:
            raise ManifestError("invalid permission manifest:\n  " + "\n  ".join(problems))
        object.__setattr__(self, "_validated", True)
        return self

    def ensure_valid(self) -> "Manifest":
        """``validate()`` once per manifest object; later calls cost nothing."""
        if not getattr(self, "_validated", False):
            self.validate()
        return self

    def _find_cycle(self) -> Optional[list[str]]:
        """The keys of one ``requires`` cycle, first key repeated at the end, or None."""
        done: set[str] = set()
        stack: list[str] = []

        def visit(key: str) -> Optional[list[str]]:
            stack.append(key)
            for other in self.features[key].requires:
                if other in stack:
                    return stack[stack.index(other):] + [other]
                if other not in done:
                    found = visit(other)
                    if found:
                        return found
            stack.pop()
            done.add(key)
            return None

        for key in self.features:
            if key not in done:
                found = visit(key)
                if found:
                    return found
        return None

    # -- reading ------------------------------------------------------------------------

    def feature(self, key: str) -> Feature:
        """The feature filed under ``key``; ``KeyError`` naming it when there is none."""
        try:
            return self.features[key]
        except KeyError:
            raise KeyError(f"no feature {key!r} in the permission manifest") from None

    def chain(self, key: str) -> list[Feature]:
        """``key``'s feature followed by every feature it requires, depth first, each once."""
        seen: dict[str, Feature] = {}

        def walk(k: str) -> None:
            if k in seen:
                return
            feature = self.feature(k)
            seen[k] = feature
            for other in feature.requires:
                walk(other)

        walk(key)
        return list(seen.values())

    def settings(self) -> list[str]:
        """Every dotted path the manifest reads, in declaration order, without duplicates.
        A caller resolves these from the guild config document to build ``values``."""
        paths: list[str] = []
        for feature in self.features.values():
            paths += feature.settings()
        return list(dict.fromkeys(paths))

    def elevated(self) -> frozenset[str]:
        """Every permission some feature needs or wants that the install does not grant.
        For a README guard test: the bot's permission table is ``install`` plus these."""
        install_bits = bits_of(self.install)
        names: set[str] = set()
        for feature in self.features.values():
            wanted = list(feature.server) + list(feature.optional_server)
            for need in feature.channels:
                wanted += list(need.perms) + list(need.optional)
            if any(r.use == "assign" for r in feature.roles):
                wanted.append("manage_roles")
            names.update(n for n in wanted if not bits_of([n]) & install_bits)
        return frozenset(names)

    # -- switches and incidents (2026-12-21) ----------------------------------------------

    def path_switch(self, path: str) -> Switch:
        """The ``Switch`` stored at ``path``: the first ``when`` switch at that path in
        manifest order, else a default ``Switch(path)`` (a ``rechecked_by`` path that
        gates nothing)."""
        for feature in self.features.values():
            for switch in feature.when:
                if switch.path == path:
                    return switch
        return Switch(path)

    def switch_check_features(self, path: str) -> list[str]:
        """Every feature switching ``path`` on starts, in manifest order: each feature with
        a ``when`` switch at ``path``, and each naming it in ``rechecked_by``. A
        ``runtime_only`` feature is left out, and so is one declaring
        ``checked_by_switch=False``. Whether each one then needs anything is
        ``evaluate``'s answer: a feature whose other switches are off needs nothing (the
        three New Members extensions while New Members Processing is off)."""
        keys: list[str] = []
        for key, feature in self.features.items():
            if feature.runtime_only or not feature.checked_by_switch:
                continue
            if any(s.path == path for s in feature.when) or path in feature.rechecked_by:
                keys.append(key)
        return keys

    def features_switched_off(self, path: str, value: Any) -> list[str]:
        """Every feature with a ``when`` switch at ``path`` that ``value`` leaves off, in
        manifest order. A feature is off when ANY of its switches is off
        (``Feature.is_on``), so each of these is off once ``value`` is saved. Empty when
        ``value`` turns the switch on, and for a path no feature is switched by."""
        keys: list[str] = []
        for key, feature in self.features.items():
            if any(s.path == path and not s.is_on(value) for s in feature.when):
                keys.append(key)
        return keys

    def incidents_cleared_by_switch(self, path: str, value: Any) -> list[str]:
        """The features whose runtime incident closes when ``value`` is saved at ``path``:
        ``features_switched_off`` without those that ``keep_incident_when_off``. An off
        feature does not run, so nothing else would ever close its incident."""
        return [key for key in self.features_switched_off(path, value)
                if not self.features[key].keep_incident_when_off]

    def incidents_cleared_by_role(self, setting: str) -> list[str]:
        """The features whose runtime incident closes when the role(s) stored at
        ``setting`` change, in manifest order: each feature with a ``RoleNeed`` reading
        ``setting``, and each naming it in ``cleared_by``. The role that failed is no
        longer configured, so nothing would ever give it again (owner ruling 2026-12-21)."""
        keys: list[str] = []
        for key, feature in self.features.items():
            if any(need.setting == setting for need in feature.roles) or setting in feature.cleared_by:
                keys.append(key)
        return keys

    def incidents_cleared_by_channel(self, setting: str) -> list[str]:
        """The features whose runtime incident closes when the channel(s) stored at
        ``setting`` change, in manifest order: each feature with a ``ChannelNeed`` reading
        ``setting``, and each naming it in ``cleared_by`` (2026-12-21, owner ruling R2,
        the same rule as a changed role): the channel that failed is no longer
        configured, so nothing would ever post there again."""
        keys: list[str] = []
        for key, feature in self.features.items():
            if any(need.setting == setting for need in feature.channels) or setting in feature.cleared_by:
                keys.append(key)
        return keys

    def incidents_cleared_by_setting(self, setting: str) -> list[str]:
        """``incidents_cleared_by_role`` then ``incidents_cleared_by_channel`` for one
        setting, each feature once, in manifest order (2026-12-21): what a save that
        CHANGED the ids stored at ``setting`` closes, whether they are roles or channels."""
        keys = set(self.incidents_cleared_by_role(setting)) | set(self.incidents_cleared_by_channel(setting))
        return [key for key in self.features if key in keys]

    def ids_mode(self, setting: str) -> str:
        """Where the ids sit in the value stored at ``setting``: the ``ids`` of the first
        channel or role need declaring it, in manifest order; "value" when none does."""
        for feature in self.features.values():
            for need in (*feature.channels, *feature.roles):
                if need.setting == setting:
                    return need.ids
        return "value"

    def is_per_target(self, key: Any) -> bool:
        """True when the feature filed under ``key`` keeps its incidents per target
        (``Feature.per_target``); False for a key the manifest does not have."""
        feature = self.features.get(key) if isinstance(key, str) else None
        return bool(getattr(feature, "per_target", False))

    def has_custom_targets(self, key: Any) -> bool:
        """True when the feature filed under ``key`` keeps its incidents per target and its
        targets are the bot's own things, not roles or channels (``Feature.target_kind``
        "custom", 2026-12-29); False for a key the manifest does not have."""
        feature = self.features.get(key) if isinstance(key, str) else None
        return self.is_per_target(key) and getattr(feature, "target_kind", "discord") == "custom"

    # -- settings locked while a master switch is off (2026-12-22, round E1) -----------

    def lock_for(self, path: str) -> Optional[SettingsLock]:
        """The first ``SettingsLock`` covering ``path`` (``SettingsLock.covers``), or None.
        None for every path of a manifest that declares no ``locks``."""
        for lock in self.locks:
            if lock.covers(path):
                return lock
        return None

    def lock_of_switch(self, switch: str) -> Optional[SettingsLock]:
        """The ``SettingsLock`` whose master switch is ``switch``, or None."""
        for lock in self.locks:
            if lock.switch == switch:
                return lock
        return None

    def lock_settings(self) -> list[str]:
        """Every path the locks read (each lock's switch, then its settings), in
        declaration order, without duplicates. Empty without ``locks``."""
        paths: list[str] = []
        for lock in self.locks:
            paths.append(lock.switch)
            paths += list(lock.settings)
        return list(dict.fromkeys(paths))

    def _lock_problems(self) -> list[str]:
        """What is wrong with the ``locks`` declarations (empty when nothing)."""
        problems: list[str] = []
        if isinstance(self.locks, SettingsLock):
            return ["locks: must be a tuple of SettingsLock, not one SettingsLock"]
        switches = {s.path for f in self.features.values() if isinstance(f, Feature)
                    for s in f.when if isinstance(s, Switch)}
        seen: set[str] = set()
        for lock in self.locks:
            if not isinstance(lock, SettingsLock):
                problems.append(f"locks: {lock!r} is not a SettingsLock")
                continue
            at = f"lock {lock.switch!r}"
            if not isinstance(lock.switch, str) or not lock.switch:
                problems.append("locks: a SettingsLock with no switch")
                continue
            if lock.switch not in switches:
                problems.append(f"{at}: not a switch of any feature")
            if lock.switch in seen:
                problems.append(f"{at}: declared twice")
            seen.add(lock.switch)
            if not isinstance(lock.label, str) or not lock.label.strip():
                problems.append(f"{at}: no label")
            if isinstance(lock.settings, str) or not lock.settings:
                problems.append(f"{at}: settings must be a non-empty tuple of paths")
            elif any(not isinstance(p, str) or not p for p in lock.settings):
                problems.append(f"{at}: an empty or non-text setting path")
            elif any(p == lock.switch or lock.switch.startswith(p + ".") for p in lock.settings):
                problems.append(f"{at}: its settings cover its own switch")
            elif any("." not in p.strip(".") for p in lock.settings):
                # Round E3 (2026-12-22): a whole section ("wyr") would lock the panel's
                # pickers but never a dashboard save, which judges dotted settings only.
                problems.append(f"{at}: a setting must be a dotted path (section.key), "
                                f"not a whole section")
            if lock.text:
                try:
                    lock.text.format(label="Feature")
                except (KeyError, IndexError, ValueError) as exc:
                    problems.append(f"{at}: text is not a template of ['label'] ({exc!r})")
        problems += self._lock_overlaps()
        return problems

    def _lock_overlaps(self) -> list[str]:
        """Settings two locks cover (round E3, 2026-12-22): ``lock_for`` answers with one
        lock only, so a setting covered twice would follow the first and ignore the other."""
        def _paths(lock) -> list[str]:
            if not isinstance(lock, SettingsLock) or isinstance(lock.settings, str):
                return []
            return [p for p in lock.settings if isinstance(p, str) and p]

        problems: list[str] = []
        locks = list(self.locks)
        for i, first in enumerate(locks):
            for second in locks[i + 1:]:
                for a in _paths(first):
                    for b in _paths(second):
                        if a == b or a.startswith(b + ".") or b.startswith(a + "."):
                            problems.append(f"lock {first.switch!r} and lock {second.switch!r}: "
                                            f"both cover {a if len(a) >= len(b) else b!r}")
        return problems


def ids_changed(before: Any, after: Any, ids_mode: str = "value") -> bool:
    """True when the ids stored in ``before`` and ``after`` differ as SETS (``read_ids``):
    a reorder, an int against its string, or None against an empty list is no change."""
    return set(read_ids(before, ids_mode)) != set(read_ids(after, ids_mode))


def _refusal_problems(where: str, refusal: Any) -> list[str]:
    """What is wrong with a ``Refusal`` declaration (empty when nothing)."""
    if not isinstance(refusal, Refusal):
        return [f"{where}: refusal is not a Refusal"]
    if not isinstance(refusal.text, str) or not refusal.text.strip():
        return [f"{where}: a refusal with no text"]
    try:
        refusal.text.format(channel="<#1>", permissions="**View Channel**", feature="Feature")
    except (KeyError, IndexError, ValueError) as exc:
        return [f"{where}: refusal text is not a template of {sorted(REFUSAL_FIELDS)} ({exc!r})"]
    return []


def _required_problems(where: str, feature: Any) -> list[str]:
    """What is wrong with a feature's ``required`` declarations (empty when nothing)."""
    required = feature.required
    if isinstance(required, Required):
        return [f"{where} required: must be a tuple of Required, not one Required"]
    problems: list[str] = []
    own_switches = {s.path for s in feature.when if isinstance(s, Switch)}
    for item in required:
        if not isinstance(item, Required):
            problems.append(f"{where} required: {item!r} is not a Required")
            continue
        at = f"{where} required {item.setting!r}"
        if not isinstance(item.setting, str) or not item.setting:
            problems.append(f"{where} required: a Required with no setting")
        if not isinstance(item.label, str) or not item.label.strip():
            problems.append(f"{at}: no label")
        if item.ids not in ID_MODES:
            problems.append(f"{at}: unknown ids mode {item.ids!r}")
        if not isinstance(item.clear_turns_off, bool):
            problems.append(f"{at}: clear_turns_off must be True or False")
        if isinstance(item.switches, str) or not item.switches:
            problems.append(f"{at}: switches must be a non-empty tuple of switch paths")
        else:
            outside = [p for p in item.switches if p not in own_switches]
            if outside:
                problems.append(f"{at}: switches {outside} are not switches of this feature")
        if item.text:
            try:
                item.text.format(feature="Feature", label="Setting")
            except (KeyError, IndexError, ValueError) as exc:
                problems.append(f"{at}: text is not a template of {sorted(REQUIRED_FIELDS)} ({exc!r})")
    return problems


def _pending_problems(where: str, feature: Any) -> list[str]:
    """What is wrong with a feature's ``pending`` declarations (empty when nothing)."""
    pending = feature.pending
    if isinstance(pending, Pending):
        return [f"{where} pending: must be a tuple of Pending, not one Pending"]
    problems: list[str] = []
    for item in pending:
        if not isinstance(item, Pending):
            problems.append(f"{where} pending: {item!r} is not a Pending")
            continue
        if isinstance(item.settings, str) or not item.settings or any(
                not isinstance(p, str) or not p for p in item.settings):
            problems.append(f"{where} pending: settings must be a non-empty tuple of paths")
        if not isinstance(item.text, str) or not item.text.strip():
            problems.append(f"{where} pending: a Pending with no text")
        if item.ids not in ID_MODES:
            problems.append(f"{where} pending: unknown ids mode {item.ids!r}")
    return problems


def _unknown(where: str, names: Iterable[str]) -> list[str]:
    if isinstance(names, str):
        return [f"{where}: permissions must be a tuple of names, not the string {names!r}"]
    bad = [n for n in names if not is_known(n)]
    return [f"{where}: unknown permission(s) {bad}"] if bad else []


# -- reading stored values --------------------------------------------------------------


def read_path(doc: Any, path: str) -> Any:
    """The value at dotted ``path`` in a (nested) dict, or None when any step is missing or
    not a dict. Never raises."""
    if not path or not isinstance(path, str):
        return None
    current = doc
    for part in path.split("."):
        if not isinstance(current, Mapping):
            return None
        try:
            current = current.get(part)
        except Exception:
            return None
        if current is None:
            return None
    return current


def has_value(value: Any) -> bool:
    """True when a stored setting holds a value (2026-12-22, ``Feature.on_while_set``).
    Never raises.

    - None, False and 0: no value;
    - text: a value unless blank (only whitespace);
    - a list, tuple, set or dict: a value when any element (a dict's values) has one, so
      ``[]``, ``[None]`` and ``{"a": None}`` are unset;
    - anything else (True, a nonzero number, an object): a value.
    """
    try:
        if value is None or value is False:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, Mapping):
            return any(has_value(v) for v in value.values())
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(has_value(v) for v in value)
        if isinstance(value, (int, float)):
            return value != 0
        return True
    except Exception:
        return False


def _as_id(raw: Any) -> Optional[str]:
    """A snowflake as a string of digits, or None for anything that is not one (a bool,
    an empty string, text, a negative number)."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return str(raw) if raw > 0 else None
    if isinstance(raw, str):
        text = raw.strip()
        return text if text.isdigit() and text.isascii() and int(text) > 0 else None
    return None


def read_ids(value: Any, ids_mode: str = "value") -> list[str]:
    """The ids in a stored value, as strings, in order, without duplicates. Never raises.

    - ``value``: one id, or a list/tuple/set of ids. A dict gives nothing.
    - ``keys``: a dict's keys. A list is read as a list of ids.
    - ``values``: a dict's values, each one id or a list of ids.

    Anything that is not a snowflake (None, a bool, text, a nested dict) is skipped.
    """
    found: list[Optional[str]] = []
    try:
        if ids_mode == "keys":
            if isinstance(value, Mapping):
                found = [_as_id(k) for k in value.keys()]
            elif isinstance(value, (list, tuple, set, frozenset)):
                found = [_as_id(v) for v in value]
        elif ids_mode == "values":
            if isinstance(value, Mapping):
                for item in value.values():
                    if isinstance(item, (list, tuple, set, frozenset)):
                        found += [_as_id(v) for v in item]
                    else:
                        found.append(_as_id(item))
        else:
            if isinstance(value, (list, tuple, set, frozenset)):
                found = [_as_id(v) for v in value]
            elif not isinstance(value, Mapping):
                found = [_as_id(value)]
    except Exception:
        return []
    return list(dict.fromkeys(i for i in found if i is not None))
