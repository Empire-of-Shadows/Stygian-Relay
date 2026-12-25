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

    from storage.layout import Layout, Feature, Divider, Item, Part, PANEL, DASHBOARD, BOTH
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Union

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


@dataclass(frozen=True)
class Part:
    """One stored value an item edits."""

    path: str
    #: The label a side uses when it draws this value on its own; "" = the item's label.
    label: str = ""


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

    # -- Soundness ---------------------------------------------------------------------

    def validate(self) -> list[str]:
        """Every problem with the declaration itself, in plain words (empty when sound).

        Duplicate top-level or sibling keys, empty keys or labels, an unknown kind or side,
        a child or part on an entry that cannot hold one, a part that is not a dotted path,
        a stored path claimed twice, two dividers in a row or a divider at the very end."""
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
                problems += self._check_items(entry.key, entry.items)
            previous = entry
        if isinstance(previous, Divider):
            problems.append(f"divider {previous.key!r} has no entry below it")
        for path, owners in self.claims().items():
            if len(owners) > 1:
                problems.append(f"{path} is claimed by more than one entry: {', '.join(owners)}")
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
            problems += self._check_items(path, item.children)
        return problems


__all__ = [
    "BOTH",
    "DASHBOARD",
    "Divider",
    "Entry",
    "Feature",
    "Item",
    "KINDS",
    "Layout",
    "MAIN_GROUP",
    "PANEL",
    "Part",
    "SIDES",
    "VALUE_KINDS",
]
