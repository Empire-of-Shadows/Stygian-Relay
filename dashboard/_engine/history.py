# VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
# Edit the master at EmpireSystems/dashboard_engine/ and run:
#     python EmpireSystems/tools/sync_dashboard_engine.py
# Drift is enforced by:
#     python EmpireSystems/tools/sync_dashboard_engine.py --check
"""dashboard_engine.history - the change history named by the settings layout (round J3, 2026-12-25).

An audit entry is stored under a ``(section, key)`` pair, and a bot's admin panel and its
dashboard write different pairs for one setting. The storage engine's ``Layout`` knows which
entry each pair belongs to (``Layout.history_match``), so the page that lists past changes can
use the names the panel and the settings page use (owner ruling 2026-12-23: the same names
everywhere, declared once). This module is what a bot's audit route needs on top of it:

- ``ChangeHistory(layout, sections=)``: ``name`` (one entry's feature and setting labels),
  ``features`` (the filter's list, in layout order), ``filter`` (the Mongo condition for "every
  change of this feature", whichever side made it) and ``counts`` (per ``(section, key)``
  totals folded into per feature totals);
- ``json_safe``: ids stored as integers, handed to a browser as text.

Names are resolved when the history is READ: stored entries never change. Whatever the layout
does not know keeps its stored section and key, and is counted, never dropped.

``sections`` names stored sections that are no settings feature (a dashboard's "discord", the
roles and channels it created): ``{section: label}``. They are listed after the features, and
name only what the layout does not.

Opt-in: a dashboard that never imports it is unchanged. Pure data: no discord, no database,
nothing imported from the storage engine (the layout is read by its attributes).
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional

#: The largest whole number a browser reads exactly (JavaScript's MAX_SAFE_INTEGER). A
#: Discord id is far above it and arrives with its last digits changed.
JS_SAFE_INTEGER = 2 ** 53 - 1

#: The section a change stored without one is counted under.
UNKNOWN_SECTION = "unknown"


def json_safe(value: Any) -> Any:
    """``value`` with every whole number a browser would round turned into text, through
    lists and dicts (a role or channel id a panel picker stored as an integer). Everything
    else, true and false included, is handed back as it is."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if -JS_SAFE_INTEGER <= value <= JS_SAFE_INTEGER else str(value)
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def _under(paths: Iterable[str]) -> str:
    """A regex for the keys lying under any of ``paths``."""
    return "(?:" + "|".join(re.escape(p) for p in sorted(paths)) + r")\."


class ChangeHistory:
    """One bot's change history read through its settings layout (see the module doc)."""

    def __init__(self, layout: Any, sections: Optional[Mapping[str, str]] = None) -> None:
        self._index = layout.history_index
        self._labels = {feature.key: feature.label for feature in layout.features()}
        self._sections = dict(sections or {})
        clash = sorted(set(self._sections) & set(self._labels))
        if clash:
            raise ValueError(f"named sections are settings features already: {', '.join(clash)}")

    def features(self) -> list[dict]:
        """``[{"key", "label"}]`` for the filter: every feature in the layout's order (one
        only the panel draws has a history too), then the named sections."""
        named = {**self._labels, **self._sections}
        return [{"key": key, "label": label} for key, label in named.items()]

    def name(self, section: Any, key: Any) -> dict:
        """What the page calls the entry stored under ``(section, key)``: ``feature`` (its
        layout key, None when the layout does not know it), ``feature_label`` (that feature's
        label, a named section's, else None) and ``setting_label`` (None when only the
        feature is known). For a None the page shows what is stored."""
        match = self._index.match(section, key)
        if match is None:
            return {"feature": None, "feature_label": self._sections.get(str(section or "")),
                    "setting_label": None}
        return {"feature": match.feature, "feature_label": self._labels[match.feature],
                "setting_label": match.label}

    def counts(self, rows: Iterable[Mapping[str, Any]]) -> list[dict]:
        """``[{"section", "key", "n"}]`` totals as ``[{"key", "label", "count"}]``: one row
        per feature, then one per named section, in ``features`` order, then one per stored
        section nobody knows, under its stored name (``unknown`` when it has none). Rows
        with no change are left out; the counts always add up to the totals given."""
        known: dict[str, int] = {}
        raw: dict[str, int] = {}
        for row in rows:
            count = int(row.get("n") or 0)
            section = str(row.get("section") or "")
            match = self._index.match(section, row.get("key"))
            if match is not None:
                known[match.feature] = known.get(match.feature, 0) + count
            elif section in self._sections:
                known[section] = known.get(section, 0) + count
            else:
                section = section or UNKNOWN_SECTION
                raw[section] = raw.get(section, 0) + count
        out = [{**feature, "count": known[feature["key"]]}
               for feature in self.features() if known.get(feature["key"])]
        return out + [{"key": s, "label": s, "count": n} for s, n in raw.items() if n]

    def filter(self, feature: str) -> dict:
        """The Mongo condition for every entry ``name`` gives ``feature`` (a layout feature's
        key or a named section): an ``$or`` over the stored ``section`` and ``key``, for the
        caller to merge into its ``guild_id`` query. An unknown key matches nothing.

        Built from the same index ``name`` reads, so a row the page shows under a feature is
        a row its filter finds. It adds no index need of its own: the caller's ``guild_id``
        plus ``created_at`` index still finds and orders the rows, and Mongo tests this on
        the ones it reads."""
        if feature in self._labels:
            sections = ({s for s, _key in self._index.pairs} | set(self._index.sections)
                        | {path.split(".", 1)[0] for path in self._index.claims})
            clauses = [c for s in sorted(sections) for c in self._clauses(s, feature)]
        elif feature in self._sections:
            clauses = self._clauses(feature, None)
        else:
            clauses = []
        return {"$or": clauses} if clauses else {"section": {"$in": []}}

    def _clauses(self, section: str, feature: Optional[str]) -> list[dict]:
        """The conditions for the entries stored under ``section`` that belong to ``feature``
        (None: to nobody the layout knows), following ``HistoryIndex.match`` rule by rule."""
        index = self._index

        def owner(match: Any) -> Optional[str]:
            return match.feature if match is not None else None

        paths = {p: owner(m) for p, m in index.claims.items() if p.startswith(f"{section}.")}
        exact = {**paths, **{key: owner(m) for (s, key), m in index.pairs.items() if s == section}}
        mine = sorted(k for k, o in exact.items() if o == feature)
        others = sorted(k for k, o in exact.items() if o != feature)
        foreign = [p for p, o in paths.items() if o != feature]

        clauses: list[dict] = []
        if index.sections.get(section) == feature:
            # The section itself is this feature's: everything in it but what is another's.
            rest: dict = {}
            if others:
                rest["$nin"] = others
            if foreign:
                rest["$not"] = {"$regex": "^" + _under(foreign)}
            clauses.append({"section": section, **({"key": rest} if rest else {})})
            if not foreign:
                return clauses
        if mine:
            clauses.append({"section": section, "key": {"$in": mine}})
        for path in sorted(p for p, o in paths.items() if o == feature):
            # Every key under a map this feature owns, but for a longer path another owns.
            nested = [p for p in foreign if p.startswith(f"{path}.")]
            besides = f"(?!{_under(p[len(path) + 1:] for p in nested)})" if nested else ""
            under: dict = {"$regex": "^" + re.escape(path) + r"\." + besides}
            taken = [k for k in others if k.startswith(f"{path}.")]
            if taken:
                under["$nin"] = taken
            clauses.append({"section": section, "key": under})
        return clauses


__all__ = ["ChangeHistory", "JS_SAFE_INTEGER", "UNKNOWN_SECTION", "json_safe"]
