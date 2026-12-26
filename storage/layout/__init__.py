# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""storage_engine.layout - one declared order and set of names for a bot's settings (2026-12-23).

A bot's admin panel (Discord) and its web dashboard list the same features and settings.
Until this package each side kept its own hand-written order and names, and they drifted
(owner ruling 2026-12-23: "the settings should be listed in the same order", with the
panel's names). A ``Layout`` is the ONE declaration both sides read: the top-level entries
in order (features and the dividers between them), each feature's groups and settings in
order, every label, and the stored paths each setting covers.

Opt-in: inert until a bot writes ``storage/settings/layout.py`` (template:
``Settings/storage/layout_reference.py``). Pure data: no discord, no database, so a
dashboard process can import it.

- ``Feature``: a top-level entry (a front-screen option of the panel, a rail entry of the
  dashboard). ``switch`` names the manifest path of its master switch, if it has one.
- ``Divider``: a heading between top-level entries. Its ``key`` is the panel's
  ``category_group`` of every feature below it, until the next divider; features above the
  first divider are in group ``MAIN_GROUP``.
- ``Item``: a setting, a switch, a group (a sub-menu on the panel, a fieldset on the
  dashboard), an action, a status screen or a link. ``key`` is the panel's children-dict
  key, unique among its siblings. ``parts`` are the stored dotted paths the item edits,
  each with the label a side uses when it draws that value on its own (a two-field form,
  a bespoke screen holding a switch and a picker).
- ``sides``: which surfaces draw it (``PANEL``, ``DASHBOARD`` or both). An item one side
  does not have yet says so here, truthfully, instead of being left out.

Paths address an entry by keys: ``"wyr_settings"``, ``"wyr_settings/wyr_schedule/wyr_hour"``.

Descriptions (round J1, 2026-12-24, owner ruling 2026-12-23: the panel and the dashboard use
the same names AND the same descriptions, declared once). Every ``Feature`` and ``Item`` may
carry three texts, all optional (``""`` = none, and a layout that declares none changes
nothing on either side):

- ``description``: what the thing is or does. The ONE text both sides show.
- ``panel_extra``: only how to operate it on the panel (the "Click **Upload JSON** below"
  instructions, "Each field autosaves independently.").
- ``dashboard_extra``: only how to operate it on the dashboard.

An extra is never a second description: anything true of the setting itself belongs in
``description``, so both sides say it. ``Layout.description(path)`` reads the shared text;
``Layout.described(path, side)`` gives what that side draws (the description, then the
side's extra, joined by a blank line). Text is the small Discord markdown the panel already
draws: ``**bold**``, ``code`` between backticks, newlines; a dashboard draws the same
markup as elements (``LayoutText``), never as HTML.

Change history (round J3, 2026-12-25, the same owner ruling: the page that lists past changes
uses these names too). An audit entry is stored under a ``(section, key)`` pair, and the two
sides write different ones for one setting: the panel its menu's key and the node's key
(``("wyr_schedule", "wyr_hour")``), the dashboard the config section and the dotted path
(``("wyr", "wyr.post_hour")``). ``Layout.history_match(section, key)`` answers which entry a
stored pair belongs to, read from the layout alone; nothing stored changes. In this order:

1. a pair an entry declares in ``history`` (for a writer whose pair cannot be derived: a
   panel node with an ``audit_section``, a dashboard save that audits a whole map);
2. the panel's own rule: ``(parent key, key)`` for an item, ``(key, key)`` for a feature, and
   ``(key, key)`` for an item too (a map editor, or a menu drawn without its parent);
3. the dashboard's rule: the key is a claimed stored path of that config section, or lies
   under one (one role's entry inside a map); the longest claimed path wins;
4. the section alone, which names only the feature: when exactly one feature claims paths in
   that config section or has a menu of that key (an entry written for a setting that no
   longer exists still belongs to its feature).

A pair several entries fit answers their feature when they share one, else None. None means
unknown: the reader shows the stored pair as it is, never drops it. A layout that declares no
``history`` is read by the other rules only.

Options (round J2, 2026-12-25, the same owner ruling: the choices of a setting read the same
on both sides). A "setting" picked from a fixed list may declare it in ``options``, in order:
``Option(value, label, description, default)``. ``value`` is what the config stores (a number
stays a number; the panel, whose choices are texts, converts it), ``description`` one short
plain line. ``default`` marks what an unset setting reads as, on a list where the panel shows
that mark: the panel writes it after the label, so a label never spells it out itself. A
setting that takes several options says ``multiple``. ``Layout.option_labels(path)`` gives the
words to any other code naming a stored value. An item declaring none changes nothing.

Readouts (round J6b, 2026-12-25, owner ruling the same day: the name beside a number or a
fact a status screen shows, "Total Suggestions" or "Posted in", is declared once too). Any
``Feature`` or ``Item`` may own some in ``readouts``, in order: ``Readout(key, label)``. A
readout is not a setting: it has no stored path, nothing saves it, and ``paths``, ``claims``,
``stored``, ``walk`` and the change history never see it. ``Layout.readout_label(path, key)``
gives one label, ``Layout.readout_labels(path)`` all of an entry's. Keys are unique on their
own entry; give them distinct names within a feature too, because a dashboard page looks one
up by its feature (``readoutLabel``). An entry declaring none changes nothing.

    from storage.layout import (
        Layout, Feature, Divider, Item, Option, Part, Readout, PANEL, DASHBOARD, BOTH)
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any, Iterable, Iterator, Optional, Union

PANEL = "panel"
DASHBOARD = "dashboard"
BOTH: tuple[str, ...] = (PANEL, DASHBOARD)
SIDES = frozenset(BOTH)

#: The panel's ``category_group`` of features above the first divider.
MAIN_GROUP = "main"

#: What an item is. A "setting" or "switch" stores values (``parts``); a "group" holds
#: ``children``; an "action" does something once; a "status" shows state; a "link" leads to
#: another screen (a dashboard builder page, a panel upload).
KINDS = frozenset({"setting", "switch", "group", "action", "status", "link"})

#: Kinds that hold stored values and so may carry ``parts``.
VALUE_KINDS = frozenset({"setting", "switch", "group", "link"})

#: Kinds that may declare ``options``: a switch is on or off, the rest store no single choice.
OPTION_KINDS = frozenset({"setting"})

#: How the panel marks a default option; never written in a label (``Option.default`` says it).
DEFAULT_MARK = "(Default)"


@dataclass(frozen=True)
class Part:
    """One stored value an item edits."""

    path: str
    #: The label a side uses when it draws this value on its own; "" = the item's label.
    label: str = ""


@dataclass(frozen=True)
class Option:
    """One choice of a setting picked from a fixed list (round J2)."""

    #: The stored value, in its stored type (text or a whole number).
    value: Union[str, int]
    label: str
    #: One short plain line saying what the choice does; "" = none.
    description: str = ""
    #: What an unset setting reads as, where the panel marks it.
    default: bool = False


@dataclass(frozen=True)
class Readout:
    """The name beside a number or fact a status screen shows (round J6b). Not a setting:
    nothing is stored or saved under it."""

    #: How code asks for it; unique on its entry.
    key: str
    label: str


@dataclass(frozen=True)
class Item:
    """A setting, switch, group, action, status screen or link, in its parent's order."""

    key: str
    label: str
    kind: str = "setting"
    parts: tuple[Part, ...] = ()
    sides: tuple[str, ...] = BOTH
    children: tuple["Item", ...] = ()
    #: A group's own master switch (its manifest path), if it has one.
    switch: str | None = None
    #: What it is or does, shown by both sides; "" = none (round J1).
    description: str = ""
    #: How to operate it on the panel only; never a second description.
    panel_extra: str = ""
    #: How to operate it on the dashboard only; never a second description.
    dashboard_extra: str = ""
    #: The ``(section, key)`` pairs its changes are stored under in the change history when
    #: neither side's own rule gives them; () = none (round J3).
    history: tuple[tuple[str, str], ...] = ()
    #: The choices of a setting picked from a fixed list, in order; () = none (round J2).
    options: tuple[Option, ...] = ()
    #: Whether several of ``options`` may be chosen at once.
    multiple: bool = False
    #: The names of the numbers and facts it shows, in order; () = none (round J6b).
    readouts: tuple[Readout, ...] = ()

    def on(self, side: str) -> bool:
        return side in self.sides


@dataclass(frozen=True)
class Feature:
    """A top-level entry: a panel front-screen option, a dashboard rail entry."""

    key: str
    label: str
    items: tuple[Item, ...] = ()
    #: The manifest path of the feature's master switch, if it has one.
    switch: str | None = None
    sides: tuple[str, ...] = BOTH
    #: What the entry itself stores when it is a single setting (Panel Access Roles).
    parts: tuple[Part, ...] = ()
    #: What it is or does, shown by both sides; "" = none (round J1).
    description: str = ""
    #: How to operate it on the panel only; never a second description.
    panel_extra: str = ""
    #: How to operate it on the dashboard only; never a second description.
    dashboard_extra: str = ""
    #: The ``(section, key)`` pairs its changes are stored under in the change history when
    #: neither side's own rule gives them; () = none (round J3).
    history: tuple[tuple[str, str], ...] = ()
    #: The names of the numbers and facts it shows, in order; () = none (round J6b).
    readouts: tuple[Readout, ...] = ()

    @property
    def children(self) -> tuple[Item, ...]:
        return self.items

    def on(self, side: str) -> bool:
        return side in self.sides


@dataclass(frozen=True)
class Divider:
    """A heading between top-level entries."""

    key: str
    label: str


Entry = Union[Feature, Divider]
Node = Union[Feature, Item]


@dataclass(frozen=True)
class HistoryMatch:
    """The layout entry a stored change history pair belongs to (round J3)."""

    #: The entry's layout path; only its feature's key when that is all the pair tells.
    path: str
    #: The setting's label (a part's own when the stored path is such a part), or None when
    #: only the feature is known.
    label: Optional[str] = None

    @property
    def feature(self) -> str:
        return self.path.split("/", 1)[0]


@dataclass(frozen=True)
class HistoryIndex:
    """Everything ``Layout.history_match`` reads, so a caller can also turn "every change of
    this feature" into a database query that agrees with it (the dashboard engine's
    ``history.py``). None as a value: several features fit, so nobody owns it."""

    #: ``(section, key)`` -> its entry (the declared pairs, then the panel's rule).
    pairs: dict[tuple[str, str], Optional[HistoryMatch]]
    #: Stored config path -> its entry; also owns every key under that path.
    claims: dict[str, Optional[HistoryMatch]]
    #: Section -> the key of the ONE feature it names.
    sections: dict[str, str]

    def match(self, section: Any, key: Any) -> Optional[HistoryMatch]:
        """The entry the stored pair belongs to, or None (see the module doc's order)."""
        section, key = str(section or ""), str(key or "")
        if (section, key) in self.pairs:
            return self.pairs[(section, key)]
        path = key if section and key.startswith(f"{section}.") else ""
        while path:
            if path in self.claims:
                return self.claims[path]
            path = path.rpartition(".")[0]
        feature = self.sections.get(section)
        return HistoryMatch(feature) if feature else None


def _one_match(found: Iterable[HistoryMatch]) -> Optional[HistoryMatch]:
    """The one entry several candidates agree on: itself, else the feature they share (which
    setting is then unknown), else None."""
    matches = list(dict.fromkeys(found))
    if len(matches) == 1:
        return matches[0]
    features = {m.feature for m in matches}
    return HistoryMatch(features.pop()) if len(features) == 1 else None


def _join(parent: str, key: str) -> str:
    return f"{parent}/{key}" if parent else key


@dataclass(frozen=True)
class Layout:
    """A bot's settings layout: top-level entries in order."""

    entries: tuple[Entry, ...]

    # -- Top level ---------------------------------------------------------------------

    def features(self, side: str | None = None) -> list[Feature]:
        """Every feature in order (only those drawn on ``side`` when given)."""
        return [e for e in self.entries
                if isinstance(e, Feature) and (side is None or e.on(side))]

    def dividers(self) -> list[Divider]:
        return [e for e in self.entries if isinstance(e, Divider)]

    def group_of(self, feature_key: str) -> str:
        """The key of the divider above a feature (``MAIN_GROUP`` above the first one)."""
        group = MAIN_GROUP
        for entry in self.entries:
            if isinstance(entry, Divider):
                group = entry.key
            elif entry.key == feature_key:
                return group
        raise KeyError(feature_key)

    # -- Lookups -----------------------------------------------------------------------

    def find(self, path: str) -> Node:
        """The feature or item at ``path`` ("feature/group/item"); KeyError when absent."""
        keys = [k for k in path.split("/") if k]
        if not keys:
            raise KeyError(path)
        node: Node | None = next((f for f in self.features() if f.key == keys[0]), None)
        for key in keys[1:]:
            if node is None:
                break
            node = next((c for c in node.children if c.key == key), None)
        if node is None:
            raise KeyError(path)
        return node

    def label(self, path: str) -> str:
        """The label declared at ``path``; KeyError when nothing is declared there."""
        return self.find(path).label

    def description(self, path: str) -> str:
        """The shared description declared at ``path`` ("" when none); KeyError when
        nothing is declared there."""
        return self.find(path).description

    def described(self, path: str, side: str) -> str:
        """What ``side`` draws as the description at ``path``: the shared description, then
        that side's extra, joined by a blank line ("" when neither is declared). KeyError
        for an unknown path, ValueError for an unknown side."""
        if side not in SIDES:
            raise ValueError(f"unknown side {side!r}")
        node = self.find(path)
        extra = node.panel_extra if side == PANEL else node.dashboard_extra
        return "\n\n".join(text for text in (node.description, extra) if text)

    def part_label(self, path: str, setting: str) -> str:
        """The label of the part storing ``setting`` on the item at ``path`` (its own
        label when declared, else the item's)."""
        node = self.find(path)
        for part in node.parts:
            if part.path == setting:
                return part.label or node.label
        raise KeyError(f"{path}: {setting}")

    def option_labels(self, path: str) -> dict[Union[str, int], str]:
        """Stored value -> label of every option declared at ``path``, in order ({} when
        none); KeyError when nothing is declared there."""
        return {option.value: option.label for option in getattr(self.find(path), "options", ())}

    def readout_label(self, path: str, key: str) -> str:
        """The label of the readout ``key`` the entry at ``path`` itself declares; KeyError
        when the path or the key is not declared."""
        for readout in self.find(path).readouts:
            if readout.key == key:
                return readout.label
        raise KeyError(f"{path}: {key}")

    def readout_labels(self, path: str) -> dict[str, str]:
        """Key -> label of every readout declared at ``path``, in order ({} when none);
        KeyError when nothing is declared there."""
        return {readout.key: readout.label for readout in self.find(path).readouts}

    def walk(self, side: str | None = None) -> Iterator[tuple[str, Node]]:
        """Every feature and item as ``(path, node)``, depth first, in order. With
        ``side``, an entry not drawn on that side is left out together with its children."""

        def _items(parent: str, items) -> Iterator[tuple[str, Node]]:
            for item in items:
                if side is not None and not item.on(side):
                    continue
                path = _join(parent, item.key)
                yield path, item
                yield from _items(path, item.children)

        for feature in self.features(side):
            yield feature.key, feature
            yield from _items(feature.key, feature.items)

    @staticmethod
    def stored(node: Node) -> list[str]:
        """The stored paths one entry claims: its own switch first, then its parts."""
        own = [node.switch] if node.switch else []
        return own + [part.path for part in node.parts]

    def paths(self, side: str | None = None) -> list[str]:
        """Every stored path the layout claims, in order (only on ``side`` when given):
        each entry's switch, then its parts."""
        return [p for _path, node in self.walk(side) for p in self.stored(node)]

    def claims(self) -> dict[str, list[str]]:
        """Stored path -> the layout paths of every entry claiming it (one, when sound)."""
        out: dict[str, list[str]] = {}
        for path, node in self.walk():
            for stored in self.stored(node):
                out.setdefault(stored, []).append(path)
        return out

    # -- Change history ----------------------------------------------------------------

    @cached_property
    def history_index(self) -> HistoryIndex:
        """The stored change history pairs, paths and sections each entry owns (round J3;
        built once, the layout never changes)."""
        declared: dict[tuple[str, str], list[HistoryMatch]] = {}
        panel: dict[tuple[str, str], list[HistoryMatch]] = {}
        alone: dict[tuple[str, str], list[HistoryMatch]] = {}
        claims: dict[str, list[HistoryMatch]] = {}
        sections: dict[str, set[str]] = {}
        for path, node in self.walk():
            keys = path.split("/")
            match = HistoryMatch(path, node.label)
            for section, key in node.history:
                declared.setdefault((section, key), []).append(match)
            if isinstance(node, Feature):
                panel.setdefault((node.key, node.key), []).append(match)
            else:
                panel.setdefault((keys[-2], node.key), []).append(match)
                alone.setdefault((node.key, node.key), []).append(match)
            if isinstance(node, Feature) or node.kind == "group":
                sections.setdefault(node.key, set()).add(keys[0])
            labels = {part.path: part.label for part in node.parts}
            for stored in self.stored(node):
                claims.setdefault(stored, []).append(
                    HistoryMatch(path, labels.get(stored) or node.label))
                sections.setdefault(stored.split(".", 1)[0], set()).add(keys[0])
        pairs = {pair: _one_match(found)
                 for rule in (alone, panel, declared) for pair, found in rule.items()}
        return HistoryIndex(
            pairs=pairs,
            claims={stored: _one_match(found) for stored, found in claims.items()},
            sections={s: next(iter(owners)) for s, owners in sections.items() if len(owners) == 1},
        )

    def history_match(self, section: Any, key: Any) -> Optional[HistoryMatch]:
        """The entry a change stored under ``(section, key)`` belongs to, with its label, or
        None when no entry or several fit (the module doc has the rules)."""
        return self.history_index.match(section, key)

    def history_path(self, section: Any, key: Any) -> Optional[str]:
        """The layout path of ``history_match``, or None."""
        match = self.history_match(section, key)
        return match.path if match else None

    # -- Soundness ---------------------------------------------------------------------

    def validate(self) -> list[str]:
        """Every problem with the declaration itself, in plain words (empty when sound).

        Duplicate top-level or sibling keys, empty keys or labels, an unknown kind or side,
        a child or part on an entry that cannot hold one, a part that is not a dotted path,
        a stored path claimed twice, a change history pair declared twice or not a pair of
        two texts, two dividers in a row or a divider at the very end, and a list of options
        or readouts that is unsound (``_check_options``, ``_check_readouts``)."""
        problems: list[str] = []
        seen_top: set[str] = set()
        previous: Entry | None = None
        for entry in self.entries:
            if not entry.key:
                problems.append("a top-level entry has an empty key")
            if entry.key in seen_top:
                problems.append(f"top-level key {entry.key!r} is declared twice")
            seen_top.add(entry.key)
            if not entry.label:
                problems.append(f"{entry.key}: empty label")
            if isinstance(entry, Divider) and isinstance(previous, Divider):
                problems.append(f"divider {entry.key!r} follows another divider with no entry between")
            if isinstance(entry, Feature):
                problems += self._check_sides(entry.key, entry.sides)
                problems += self._check_parts(entry.key, self._switch_parts(entry) + entry.parts)
                problems += self._check_readouts(entry.key, entry.readouts)
                problems += self._check_items(entry.key, entry.items)
            previous = entry
        if isinstance(previous, Divider):
            problems.append(f"divider {previous.key!r} has no entry below it")
        for path, owners in self.claims().items():
            if len(owners) > 1:
                problems.append(f"{path} is claimed by more than one entry: {', '.join(owners)}")
        problems += self._check_history()
        return problems

    def _check_history(self) -> list[str]:
        problems: list[str] = []
        owners: dict[tuple, list[str]] = {}
        for path, node in self.walk():
            for pair in node.history:
                if not (isinstance(pair, tuple) and len(pair) == 2
                        and all(isinstance(text, str) and text for text in pair)):
                    problems.append(f"{path}: history {pair!r} is not a (section, key) pair")
                    continue
                owners.setdefault(pair, []).append(path)
        for pair, paths in owners.items():
            if len(paths) > 1:
                problems.append(f"history {pair!r} is declared twice: {', '.join(paths)}")
        return problems

    @staticmethod
    def _check_sides(path: str, sides) -> list[str]:
        if not sides:
            return [f"{path}: drawn on no side"]
        unknown = [s for s in sides if s not in SIDES]
        return [f"{path}: unknown side {s!r}" for s in unknown]

    @staticmethod
    def _switch_parts(node: Node) -> tuple[Part, ...]:
        return (Part(node.switch),) if node.switch else ()

    @staticmethod
    def _check_parts(path: str, parts) -> list[str]:
        problems = []
        for part in parts:
            if "." not in part.path or part.path.startswith(".") or part.path.endswith("."):
                problems.append(f"{path}: part {part.path!r} is not a dotted config path")
        return problems

    @staticmethod
    def _check_options(path: str, item: Item) -> list[str]:
        """Options on a kind that holds none, a value that is no text or whole number or of
        another type than the first, a value declared twice (as text, as the panel sends it),
        an empty label, a label spelling out the default mark, more than one default where
        only one option can be chosen."""
        problems: list[str] = []
        if item.options and item.kind not in OPTION_KINDS:
            problems.append(f"{path}: a {item.kind} has no options")
        seen: set[str] = set()
        for option in item.options:
            value = option.value
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                problems.append(f"{path}: option {value!r} is not a text or a whole number")
            elif type(value) is not type(item.options[0].value):
                problems.append(f"{path}: option {value!r} is of another type than the first one")
            if str(value) in seen:
                problems.append(f"{path}: option {value!r} is declared twice")
            seen.add(str(value))
            if not option.label:
                problems.append(f"{path}: option {value!r} has an empty label")
            elif DEFAULT_MARK in option.label:
                problems.append(f"{path}: option {value!r} writes {DEFAULT_MARK} in its label; "
                                f"declare default=True instead")
        if not item.multiple and sum(1 for option in item.options if option.default) > 1:
            problems.append(f"{path}: more than one default on a single choice")
        return problems

    @staticmethod
    def _check_readouts(path: str, readouts) -> list[str]:
        """Readouts that are no tuple (a lone ``Readout`` missing its comma), a member that
        is no ``Readout``, a key or label that is empty or no text, a key declared twice."""
        if not isinstance(readouts, (tuple, list)):
            return [f"{path}: readouts {readouts!r} is not a tuple"]
        problems: list[str] = []
        seen: set[str] = set()
        for readout in readouts:
            if not isinstance(readout, Readout):
                problems.append(f"{path}: {readout!r} is not a Readout")
                continue
            key = readout.key
            if not isinstance(key, str) or not key:
                problems.append(f"{path}: a readout has an empty key")
            elif key in seen:
                problems.append(f"{path}: readout {key!r} is declared twice")
            else:
                seen.add(key)
            if not isinstance(readout.label, str) or not readout.label:
                problems.append(f"{path}: readout {key!r} has an empty label")
        return problems

    def _check_items(self, parent: str, items) -> list[str]:
        problems: list[str] = []
        seen: set[str] = set()
        for item in items:
            path = _join(parent, item.key)
            if not item.key:
                problems.append(f"{parent}: an item has an empty key")
            if item.key in seen:
                problems.append(f"{parent}: key {item.key!r} is declared twice")
            seen.add(item.key)
            if not item.label:
                problems.append(f"{path}: empty label")
            if item.kind not in KINDS:
                problems.append(f"{path}: unknown kind {item.kind!r}")
            if item.children and item.kind != "group":
                problems.append(f"{path}: only a group holds children")
            if item.parts and item.kind not in VALUE_KINDS:
                problems.append(f"{path}: a {item.kind} stores nothing, so it has no parts")
            if item.switch and item.kind != "group":
                problems.append(f"{path}: only a group has a switch of its own")
            problems += self._check_sides(path, item.sides)
            problems += self._check_parts(path, self._switch_parts(item) + item.parts)
            problems += self._check_options(path, item)
            problems += self._check_readouts(path, item.readouts)
            problems += self._check_items(path, item.children)
        return problems


__all__ = [
    "BOTH",
    "DASHBOARD",
    "DEFAULT_MARK",
    "Divider",
    "Entry",
    "Feature",
    "HistoryIndex",
    "HistoryMatch",
    "Item",
    "KINDS",
    "Layout",
    "MAIN_GROUP",
    "OPTION_KINDS",
    "Option",
    "PANEL",
    "Part",
    "Readout",
    "SIDES",
    "VALUE_KINDS",
]
