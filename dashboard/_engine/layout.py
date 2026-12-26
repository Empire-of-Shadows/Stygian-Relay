# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""dashboard_engine.layout - a bot's settings layout, as its dashboard draws it (round G1b, 2026-12-23).

The storage engine's ``Layout`` (``storage/settings/layout.py`` in a bot) is the ONE
declaration of the order and the names a bot's admin panel and its dashboard share (owner
rulings 2026-12-23). ``layout_payload`` turns it into the JSON a dashboard page reads: the
entries one side draws, in order, with the dividers between them, and for every stored
value the settings locks it sits under, taken from the bot's permission manifest, so the
page hides a feature's settings while that feature is off exactly where the panel does.

Opt-in: a dashboard that never calls it is unchanged. Pure data: no discord, no database,
and nothing imported from the storage engine (the layout and the manifest are read by
their attributes), so it loads anywhere.

Payload::

    {"side": "dashboard",
     "entries": [{"type": "divider", "key", "label"} |
                 {"type": "feature", "key", "label", "group", "kind": "feature",
                  "description", "extra", "locks": [], "switch": PART | None,
                  "parts": [PART], "items": [NODE],
                  "readouts": {key: label}  # only on an entry that declares some}],
     "locks": {switch_path: label}}
    NODE = {"key", "label", "kind", "description", "extra", "locks",
            "switch": PART | None, "parts": [PART], "items": [NODE],
            "options": [OPTION],  # only on an item that declares some
            "readouts": {key: label}  # only on an item that declares some}
    PART = {"path", "label", "locks"}
    OPTION = {"value", "label", "description", "default"}

``description`` is the entry's shared description and ``extra`` that side's own operating
text (``panel_extra`` or ``dashboard_extra``), both strings, "" when the layout declares
none (round J1, 2026-12-24: the panel and the dashboard show the same descriptions). Both
are the small Discord markdown the panel draws; the frontend draws them with
``LayoutText``, never as HTML.

``options`` are the choices of a setting picked from a fixed list, in order (round J2,
2026-12-25: the panel and the dashboard offer the same choices in the same words). ``value``
keeps its stored type, ``description`` is a plain line ("" when none), ``default`` a bool.
The key is left out for an item that declares none, so a layout without options answers
exactly what it did before.

``readouts`` are the names of the numbers and facts a status screen shows, in declared order
(round J6b, 2026-12-25: the panel and the dashboard read the same words). They are not
settings, so they carry no path and no locks. The key is left out for a feature or item that
declares none, and an item another side draws takes its readouts with it: names both sides
need belong on an entry both sides draw (the feature, usually).

``locks`` on a part are the master switch paths whose settings lock covers it, outermost
first; the page draws the part only while every one of them is on. The rules:

- a part is under the manifest lock covering its path (``Manifest.lock_for``);
- a feature's own master switch is never locked;
- a group's own switch with no lock of its own sits under the lock of the switch it is
  nested in (as the panel hides a locked menu's sub-menus, round F1), and everything
  inside a group with a switch is under that switch's locks first;
- a node's ``locks`` are its first part's (a node with no parts: the group it sits in).

A divider is sent only when an entry of ``side`` follows it before the next divider, so a
side never draws an empty heading.
"""

from __future__ import annotations

from typing import Any, Optional

#: The group of the entries above the first divider (``storage.layout.MAIN_GROUP``).
MAIN_GROUP = "main"

DASHBOARD = "dashboard"


def _is_divider(entry: Any) -> bool:
    """A layout ``Divider`` (a feature carries ``items``, a divider does not)."""
    return not hasattr(entry, "items")


def _on(node: Any, side: str) -> bool:
    return side in tuple(getattr(node, "sides", ()) or ())


def _dedupe(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(p for p in paths if p))


class _Locks:
    """The manifest's settings locks, read by attribute (None or no ``locks``: none)."""

    def __init__(self, manifest: Any) -> None:
        self._locks = tuple(getattr(manifest, "locks", ()) or ()) if manifest is not None else ()

    def covering(self, path: str) -> Optional[str]:
        """The master switch of the first lock covering ``path``, or None."""
        for lock in self._locks:
            covers = getattr(lock, "covers", None)
            if callable(covers) and covers(path):
                return lock.switch
        return None

    def of_switch(self, switch: Optional[str]) -> Optional[str]:
        """``switch`` itself when a lock has it as its master switch, else None."""
        if not switch:
            return None
        return switch if any(lock.switch == switch for lock in self._locks) else None

    def labels(self) -> dict[str, str]:
        return {lock.switch: lock.label for lock in self._locks}


def _texts(node: Any, side: str) -> dict:
    """The entry's shared description and ``side``'s extra ("" when undeclared)."""
    return {
        "description": getattr(node, "description", "") or "",
        "extra": getattr(node, f"{side}_extra", "") or "",
    }


def _options(node: Any) -> dict:
    """``{"options": [...]}`` for an item that declares some, else {}."""
    options = tuple(getattr(node, "options", ()) or ())
    if not options:
        return {}
    return {"options": [{"value": o.value, "label": o.label,
                         "description": o.description or "", "default": bool(o.default)}
                        for o in options]}


def _readouts(node: Any) -> dict:
    """``{"readouts": {key: label}}`` for an entry that declares some, else {}."""
    readouts = tuple(getattr(node, "readouts", ()) or ())
    return {"readouts": {r.key: r.label for r in readouts}} if readouts else {}


def _part(path: str, label: str, inherited: list[str], locks: _Locks) -> dict:
    return {"path": path, "label": label,
            "locks": _dedupe(inherited + [locks.covering(path) or ""])}


def _node(node: Any, side: str, locks: _Locks, inherited: list[str],
          context: Optional[str]) -> dict:
    """One item, its switch, parts and children (those drawn on ``side``)."""
    switch_path = getattr(node, "switch", None)
    switch = None
    inside = inherited
    inner_context = context
    if switch_path:
        own = locks.covering(switch_path)
        switch_locks = _dedupe(inherited + [own or context or ""])
        switch = {"path": switch_path, "label": "", "locks": switch_locks}
        inside = switch_locks
        inner_context = locks.of_switch(switch_path) or context
    parts = [_part(p.path, p.label or node.label, inside, locks) for p in node.parts]
    children = [_node(child, side, locks, inside, inner_context)
                for child in getattr(node, "children", ()) if _on(child, side)]
    own_locks = parts[0]["locks"] if parts and node.kind != "group" else list(inherited)
    return {
        "key": node.key,
        "label": node.label,
        "kind": node.kind,
        **_texts(node, side),
        "locks": own_locks,
        "switch": switch,
        "parts": parts,
        "items": children,
        **_options(node),
        **_readouts(node),
    }


def _feature(feature: Any, group: str, side: str, locks: _Locks) -> dict:
    switch_path = getattr(feature, "switch", None)
    context = locks.of_switch(switch_path)
    switch = {"path": switch_path, "label": "", "locks": []} if switch_path else None
    parts = [_part(p.path, p.label or feature.label, [], locks) for p in feature.parts]
    items = [_node(item, side, locks, [], context)
             for item in feature.items if _on(item, side)]
    return {
        "type": "feature",
        "key": feature.key,
        "label": feature.label,
        "group": group,
        "kind": "feature",
        **_texts(feature, side),
        "locks": [],
        "switch": switch,
        "parts": parts,
        "items": items,
        **_readouts(feature),
    }


def layout_payload(layout: Any, manifest: Any = None, side: str = DASHBOARD) -> dict:
    """What a dashboard page needs to draw ``layout`` on ``side`` (see the module doc).

    ``manifest`` is the bot's permission manifest (its ``locks``); None draws nothing
    locked. Never raises for a sound layout (``Layout.validate()`` is the bot's test)."""
    locks = _Locks(manifest)
    entries: list[dict] = []
    group = MAIN_GROUP
    waiting: Optional[dict] = None
    for entry in layout.entries:
        if _is_divider(entry):
            group = entry.key
            waiting = {"type": "divider", "key": entry.key, "label": entry.label}
            continue
        if not _on(entry, side):
            continue
        if waiting is not None:
            entries.append(waiting)
            waiting = None
        entries.append(_feature(entry, group, side, locks))
    return {"side": side, "entries": entries, "locks": locks.labels()}


__all__ = ["DASHBOARD", "MAIN_GROUP", "layout_payload"]
