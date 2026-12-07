# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""How a slash command or a component becomes a usage name.

Pure functions, no discord.py import: the caller hands over the command object or the raw
``custom_id`` string.

A usage name must be STABLE: the same feature has to land on the same counter every time,
or the data turns into one counter per click. Commands are easy, discord.py gives every
command a ``qualified_name``. Components are not: a ``custom_id`` often carries a guild id,
a quote id, a per-render nonce, or is discord.py's own random hex. So a bot declares which
id prefixes it owns and how many leading ``:`` segments of each form the stable name, and
anything that matches no rule is not counted at all. That is what keeps random ids and
nonces (and with them anything that could identify a message or a member) out of the data.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

#: The separator the ecosystem's ``feature:action:target`` ids use.
SEPARATOR = ":"

#: Longest name ``safe_key`` keeps.
MAX_KEY_LENGTH = 64

_UNSAFE_KEY_CHARS = (".", "$", "\x00")


def command_usage_name(command: Any) -> Optional[str]:
    """The command's ``qualified_name`` exactly as discord.py gives it.

    ``"quote add"`` for a subcommand, ``"admin panel"`` for a grouped one, ``"help"`` for a
    top-level one, ``"Quote this"`` for a context menu. None when the object carries no
    usable name.
    """
    name = getattr(command, "qualified_name", None)
    if not isinstance(name, str) or not name.strip():
        return None
    return name


def component_usage_name(custom_id: Any, rules: Mapping[str, int]) -> Optional[str]:
    """The stable usage name of a component ``custom_id``, or None when it is not counted.

    ``rules`` maps an id PREFIX to the number of leading ``:`` segments that form the stable
    name, e.g. ``{"decree:q": 3, "eos": 3}``: ``decree:q:like:123:abc`` becomes
    ``decree:q:like``.

    - A prefix matches on whole segments, never on a substring: ``decree:q`` matches
      ``decree:q:like:1`` but not ``decree:quote:like`` or ``decree:qx:like``.
    - The longest matching prefix (in segments) wins.
    - An id that matches no rule, has fewer segments than its rule needs, or has an empty
      segment inside the name returns None.
    - A rule whose count is not a whole number at least as long as its own prefix is
      ignored, so a mistyped rule never counts a shorter name than the prefix it declares.
    """
    if not isinstance(custom_id, str) or not custom_id or not rules:
        return None
    segments = custom_id.split(SEPARATOR)

    best_prefix_len = -1
    best_count = 0
    for prefix, count in rules.items():
        if not isinstance(prefix, str) or not prefix:
            continue
        if isinstance(count, bool) or not isinstance(count, int):
            continue
        prefix_segments = prefix.split(SEPARATOR)
        if count < len(prefix_segments):
            continue
        if segments[: len(prefix_segments)] != prefix_segments:
            continue
        if len(prefix_segments) > best_prefix_len:
            best_prefix_len = len(prefix_segments)
            best_count = count

    if best_prefix_len < 0 or len(segments) < best_count:
        return None
    name_segments = segments[:best_count]
    if any(not part for part in name_segments):
        return None
    return SEPARATOR.join(name_segments)


def safe_key(name: Any) -> Optional[str]:
    """Make a usage name safe as one MongoDB field key.

    ``.`` would split the key into a nested path, a leading ``$`` reads as an operator and
    NUL is refused by the server, so all three become ``_``. The result is stripped and
    capped at ``MAX_KEY_LENGTH`` characters; an empty result is None.
    """
    if not isinstance(name, str):
        return None
    key = name
    for char in _UNSAFE_KEY_CHARS:
        key = key.replace(char, "_")
    key = key.strip()[:MAX_KEY_LENGTH].strip()
    return key or None


def feature_usage_name(feature: Any, metric: Any = "use") -> Optional[str]:
    """Build a stable ``<feature>:<metric>`` usage key, or None when either part is empty.

    Both parts are stripped and lowercased, and colons inside either part become ``_`` so
    ``split_feature_key`` always recovers the exact feature and metric.
    """
    if not isinstance(feature, str) or not isinstance(metric, str):
        return None
    feat = feature.strip().lower().replace(SEPARATOR, "_")
    met = metric.strip().lower().replace(SEPARATOR, "_")
    if not feat or not met:
        return None
    return safe_key(f"{feat}{SEPARATOR}{met}")


def split_feature_key(key: Any) -> Optional[tuple[str, str]]:
    """Split a recorded ``<feature>:<metric>`` key back into ``(feature, metric)``.

    A plain key without ``:`` is treated as ``(key, "use")``. Returns None for non-strings
    or empty parts.
    """
    if not isinstance(key, str):
        return None
    text = key.strip()
    if not text:
        return None
    if SEPARATOR not in text:
        return text, "use"
    feat, met = text.split(SEPARATOR, 1)
    feat = feat.strip()
    met = met.strip()
    if not feat or not met:
        return None
    return feat, met
