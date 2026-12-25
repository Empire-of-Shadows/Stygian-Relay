# ---------------------------------------------------------------------------
# VENDORED from admin_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/admin_engine/ and run:
#     python tools/sync_admin_engine.py
# Drift is enforced by:  python tools/sync_admin_engine.py --check
# ---------------------------------------------------------------------------
"""Order a panel tree by the bot's declared settings layout (2026-12-23, opt-in).

The storage engine's ``storage.layout.Layout`` is the ONE declaration of the order and the
names a bot's admin panel and dashboard share (owner ruling 2026-12-23). ``apply_layout``
makes the panel follow it, once, at import, right after the bot's ``MAIN_PANEL`` is built:

- every menu's ``children`` dict is put in the layout's order, in place (the dict object
  stays the same, so every reference to it sees the new order), at every level, following
  a section node's ``section_menu`` where its leaves live outside ``children``;
- every top-level child's ``category_group`` is the key of the divider above it in the
  layout (``"main"`` above the first one), and the root's ``dividers`` are the layout's
  dividers, so the front screen's select draws each divider where its group starts.

Because the dicts themselves are reordered, everything that walks ``children`` (the
overview lines and select, the menu pages, the "N of M configured" badges, the
hidden-while-off keys, ``validate_panel``) sees one order with no change of its own.

Labels are NOT written here: the bot's node constructors read them from the layout
(``LAYOUT.label("feature/item")``), so a node's label is the layout's from the moment it
exists. A label that still differs is reported.

Descriptions likewise (round J1, 2026-12-24): a node's ``description`` is the layout's
``described(path, "panel")`` (the shared description, then the panel extra), read by the
bot's constructors. One that differs is reported, but only for an entry that declares a
description or a panel extra; an entry declaring neither is never checked, so a layout
without descriptions reports exactly what it did before.

Options likewise (round J2, 2026-12-25): a choice node's ``options`` are
``panel_options(LAYOUT.find(path))``, the layout's choices in the shape a node takes, with
" (Default)" after the label of the declared default, because the engine finds a node's
default by that mark (``views/panel_engine.py`` ``_get_default_option_value``). A node whose
options differ is reported, only for an entry that declares some.

A mismatch never raises: it is a problem in the returned list, also logged as a warning,
and the panel keeps working. A node the layout does not declare keeps its place relative
to the other undeclared nodes, after every declared one; a panel item the layout declares
with no node is skipped. The bot's tests assert the list is empty.

A bot without a layout never calls this, and its panel is exactly as before.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

logger = logging.getLogger("PanelLayout")

#: The side of the layout the panel draws (``storage.layout.PANEL``), spelled out so this
#: module imports nothing from the storage engine.
PANEL_SIDE = "panel"


def _section_menu(node: Any) -> Any:
    """The menu a section node draws (its leaves are not in ``children``), or None."""
    return getattr(node, "section_menu", None)


def _menu_of(node: Any) -> Any:
    """The node whose ``children`` hold this node's entries: itself, or its section menu."""
    if getattr(node, "children", None):
        return node
    return _section_menu(node)


def _on_panel(entry: Any) -> bool:
    return PANEL_SIDE in getattr(entry, "sides", (PANEL_SIDE,))


def _reorder(menu: Any, entries: Iterable[Any], where: str, problems: list[str]) -> list[tuple[Any, Any]]:
    """Put ``menu.children`` in the order of ``entries`` (in place). Returns the
    ``(node, entry)`` pairs that matched, in order."""
    children = menu.children
    declared = [e for e in entries if _on_panel(e)]
    matched: list[tuple[Any, Any]] = []
    ordered: list[tuple[str, Any]] = []
    for entry in declared:
        node = children.get(entry.key)
        if node is None:
            problems.append(f"{where}: the layout declares {entry.key!r} on the panel, but no node has that key")
            continue
        ordered.append((entry.key, node))
        matched.append((node, entry))
    laid = {key for key, _node in ordered}
    for key, node in children.items():
        if key not in laid:
            problems.append(f"{where}: node {key!r} is not in the layout (kept after the declared ones)")
            ordered.append((key, node))
    if list(children.keys()) != [key for key, _node in ordered]:
        children.clear()
        children.update(ordered)
    return matched


def _check_label(node: Any, entry: Any, where: str, problems: list[str]) -> None:
    label = getattr(node, "label", None)
    if label != entry.label:
        problems.append(f"{where}: the node's label {label!r} is not the layout's {entry.label!r}")


def panel_description(entry: Any) -> str:
    """What the panel draws as ``entry``'s description: its shared ``description``, then its
    ``panel_extra``, joined by a blank line ("" when neither is declared). The same text as
    ``Layout.described(path, "panel")``, read off the entry so a layout entry without the
    round J1 fields reads as declaring none."""
    texts = (getattr(entry, "description", "") or "", getattr(entry, "panel_extra", "") or "")
    return "\n\n".join(text for text in texts if text)


def _check_description(node: Any, entry: Any, where: str, problems: list[str]) -> None:
    """Report a node whose description is not the layout's (round J1), only for an entry that
    declares a description or a panel extra: an undeclared one is never checked."""
    expected = panel_description(entry)
    if not expected:
        return
    description = getattr(node, "description", None)
    if description != expected:
        problems.append(
            f"{where}: the node's description {description!r} is not the layout's {expected!r}")


#: What follows a default option's label on the panel. ``_get_default_option_value`` looks
#: for it and ``_option_label`` takes it off again, so both must know these exact characters.
DEFAULT_SUFFIX = " (Default)"


def panel_options(entry: Any) -> list[tuple]:
    """``entry``'s declared options as a panel node's ``options``: ``(value, label)``, or
    ``(value, label, description)`` for one with a description, the value as text, the
    default's label ending in ``DEFAULT_SUFFIX``. [] for an entry declaring none."""
    out: list[tuple] = []
    for option in getattr(entry, "options", ()) or ():
        label = f"{option.label}{DEFAULT_SUFFIX}" if option.default else option.label
        head = (str(option.value), label)
        out.append((*head, option.description) if option.description else head)
    return out


def _check_options(node: Any, entry: Any, where: str, problems: list[str]) -> None:
    """Report a node whose options are not the layout's (round J2), only for an entry that
    declares some: a list the layout does not know is never checked."""
    expected = panel_options(entry)
    if not expected:
        return
    options = [tuple(option) for option in getattr(node, "options", None) or ()]
    if options != expected:
        problems.append(f"{where}: the node's options {options!r} are not the layout's {expected!r}")


def _apply_below(node: Any, entry: Any, where: str, problems: list[str]) -> None:
    _check_label(node, entry, where, problems)
    _check_description(node, entry, where, problems)
    _check_options(node, entry, where, problems)
    children = tuple(getattr(entry, "children", ()) or ())
    menu = _menu_of(node)
    if menu is None:
        if any(_on_panel(c) for c in children):
            problems.append(f"{where}: the layout declares entries under it, but the node has none")
        return
    for child, child_entry in _reorder(menu, children, where, problems):
        _apply_below(child, child_entry, f"{where}/{child_entry.key}", problems)


def apply_layout(root: Any, layout: Any) -> list[str]:
    """Order ``root`` (the bot's ``MAIN_PANEL``) by ``layout``; returns every mismatch.

    Safe to call more than once (a second call changes nothing). Never raises for a
    mismatch; each one is logged as a warning and returned."""
    problems: list[str] = []
    try:
        problems += [f"layout: {p}" for p in layout.validate()]
        features = layout.features()
        for node, feature in _reorder(root, features, "(root)", problems):
            node.category_group = layout.group_of(feature.key)
            _apply_below(node, feature, feature.key, problems)
        root.dividers = tuple((d.key, d.label) for d in layout.dividers())
    except Exception as exc:  # a broken declaration must not stop the panel loading
        problems.append(f"the layout could not be applied: {type(exc).__name__}: {exc}")
    for problem in problems:
        logger.warning("Panel layout: %s", problem)
    return problems


__all__ = ["apply_layout", "panel_description", "panel_options", "DEFAULT_SUFFIX", "PANEL_SIDE"]
