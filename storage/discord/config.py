# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""Configuration + spec builder for the discord guild-snapshot layer.

Everything the legacy ``GuildCacheManager`` hardcoded lives here as tunable config: the
collection registry keys, the "dangerous"/"moderation" permission sets, the suspicious-member
threshold, the account-age buckets, the analytics timezone, and the freshness TTL. Defaults
reproduce the legacy behavior field-for-field (except the timezone default, which is now
``UTC`` rather than ``America/Chicago`` - set it explicitly if you want the old clock).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from ..snapshots.spec import SnapshotSpec

# Registry keys the snapshot collections are declared under in the bot's define_collections.
DEFAULT_KEYS: Dict[str, str] = {
    "guild": "serverdata_guilds",
    "channels": "serverdata_channels",
    "roles": "serverdata_roles",
    "members": "serverdata_members",
    "analytics": "serverdata_analytics",
    "events": "serverdata_events",
}

# Permissions that flag a role as high-impact / moderation-capable (legacy defaults).
DANGEROUS_PERMISSIONS: Tuple[str, ...] = (
    "administrator", "manage_guild", "manage_roles", "manage_channels",
    "kick_members", "ban_members", "manage_messages", "mention_everyone",
)
MODERATION_PERMISSIONS: Tuple[str, ...] = (
    "kick_members", "ban_members", "manage_messages",
    "mute_members", "deafen_members", "move_members",
)

# (bucket label, inclusive upper bound in days). ``None`` upper bound = catch-all.
DEFAULT_AGE_BUCKETS: Tuple[Tuple[str, "int | None"], ...] = (
    ("0-7", 7), ("8-30", 30), ("31-90", 90), ("91+", None),
)


# Every field ``extract_members`` writes. The store adds ``updated_at`` to each row.
MEMBER_FIELDS: Tuple[str, ...] = (
    "guild_id", "id", "username", "global_name", "display_name", "discriminator", "bot",
    "system", "joined_at", "premium_since", "roles", "role_count", "top_role_id",
    "top_role_position", "permissions", "avatar_url", "created_at", "account_age_days",
    "suspicious_indicators", "is_owner", "guild_permissions_value", "voice_channel_id",
)
# What the store finds a member row by; stored whatever ``member_fields`` says.
MEMBER_KEY_FIELDS: Tuple[str, ...] = ("guild_id", "id")


@dataclass
class GuildSnapshotConfig:
    """Tunables for :class:`~storage_engine.discord.service.GuildSnapshotService`.

    Two opt-ins limit what is stored about members (2026-12-27). Both default to storing
    everything, as before they existed:

    ``member_fields``: the fields a member row keeps, names from :data:`MEMBER_FIELDS`
    (``None`` = all). The key fields and the store's ``updated_at`` are always kept. A name
    that is not a field raises ``ValueError``.

    ``store_channel_members``: ``False`` leaves out of a channel row the ids of the members in
    a voice channel (``user_list``; the count stays) and every permission overwrite that is
    not a role's.

    The snapshot only upserts, so a field a bot stops storing stays on old rows until a
    migration unsets it.
    """

    timezone: str = "UTC"
    freshness_ttl: float = 3600.0
    dangerous_permissions: Tuple[str, ...] = DANGEROUS_PERMISSIONS
    moderation_permissions: Tuple[str, ...] = MODERATION_PERMISSIONS
    suspicious_new_account_days: int = 7
    age_buckets: Tuple[Tuple[str, "int | None"], ...] = DEFAULT_AGE_BUCKETS
    cache_version: str = "3.0"
    keys: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_KEYS))
    member_fields: Optional[Tuple[str, ...]] = None
    store_channel_members: bool = True

    def __post_init__(self) -> None:
        if self.member_fields is None:
            return
        unknown = [name for name in self.member_fields if name not in MEMBER_FIELDS]
        if isinstance(self.member_fields, str) or unknown:
            raise ValueError(f"member_fields names no member field: {self.member_fields!r}")

    def stores_member_field(self, name: str) -> bool:
        """Whether a member row keeps ``name``."""
        return (self.member_fields is None or name in self.member_fields
                or name in MEMBER_KEY_FIELDS)


def build_specs(keys: Dict[str, str]) -> list[SnapshotSpec]:
    """Build the five guild snapshot specs from a keys mapping.

    ``guild`` is the root (its ``updated_at`` drives freshness); ``members`` chunks at 1000.
    """
    return [
        SnapshotSpec("guild", keys["guild"], ("id",), "id", is_root=True),
        SnapshotSpec("channels", keys["channels"], ("guild_id", "id"), "guild_id"),
        SnapshotSpec("roles", keys["roles"], ("guild_id", "id"), "guild_id"),
        SnapshotSpec("members", keys["members"], ("guild_id", "id"), "guild_id", chunk_size=1000),
        SnapshotSpec("analytics", keys["analytics"], ("guild_id", "date"), "guild_id"),
    ]
