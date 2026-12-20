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

ID_MODES: frozenset[str] = frozenset({"value", "keys", "values"})
ROLE_USES: frozenset[str] = frozenset({"assign", "ping", "grant_access"})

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


@dataclass(frozen=True)
class ChannelNeed:
    """The channel(s) stored at ``setting`` need ``perms``; ``optional`` are warned about,
    never refused.

    ``ids`` says where the ids sit in the stored value: ``value`` (one id or a list of
    ids), ``keys`` (a dict keyed by channel id) or ``values`` (a dict whose values are
    channel ids, or lists of them). ``label`` names the setting for an admin.
    """

    setting: str
    perms: tuple[str, ...]
    optional: tuple[str, ...] = ()
    ids: IdsMode = "value"
    label: str = ""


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
    """

    key: str
    label: str
    when: tuple[Switch, ...] = ()
    server: tuple[str, ...] = ()
    optional_server: tuple[str, ...] = ()
    channels: tuple[ChannelNeed, ...] = ()
    roles: tuple[RoleNeed, ...] = ()
    requires: tuple[str, ...] = ()

    def is_on(self, values: Mapping[str, Any]) -> bool:
        """True when every ``when`` switch is on in ``values`` (always, without switches)."""
        return all(switch.is_on(values.get(switch.path)) for switch in self.when)

    def settings(self) -> list[str]:
        """The dotted paths this feature reads (its switches, channels and roles), in
        declaration order, without duplicates. Not the required features' paths."""
        paths = [s.path for s in self.when]
        paths += [c.setting for c in self.channels]
        paths += [r.setting for r in self.roles]
        return list(dict.fromkeys(paths))


@dataclass(frozen=True)
class Manifest:
    """A bot's install permissions and its features.

    ``features`` may be given as a mapping keyed by feature key or as an iterable of
    ``Feature``; either way it is stored as a read-only mapping. Two features with one key
    in an iterable raise ``ManifestError`` at construction.
    """

    install: frozenset[str]
    features: Mapping[str, Feature] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "install", frozenset(self.install))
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
