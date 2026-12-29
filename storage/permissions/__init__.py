# ---------------------------------------------------------------------------
# VENDORED from storage_engine/ - DO NOT EDIT HERE.
# Edit the master at <repo-root>/EmpireSystems/storage_engine/ and run:
#     python tools/sync_storage_engine.py
# Drift is enforced by:  python tools/sync_storage_engine.py --check
# ---------------------------------------------------------------------------
"""storage_engine.permissions - the fleet's shared permission core (2026-12-20).

One declaration per bot of what each feature needs from Discord (a ``Manifest`` in the
bot's ``storage/settings/permissions.py``), one evaluator that reads it against facts about
a server, and one record of runtime failures. Opt-in: inert until a bot wires it. Design:
the vault note ``02 - EmpireSystems/Permission System Design.md``.

Discord-free, so a dashboard can import it::

    from storage.permissions import (
        Manifest, Feature, Switch, ChannelNeed, RoleNeed,     # the declaration
        evaluate, evaluate_switch_on, evaluate_action,       # the checks
        evaluate_setting,                                    # one picker's save
        evaluate_switch_path_on, switch_path_settings,       # one switch, several features
        Refusal, ids_changed,                                # a need's own words; role changes
        Required, evaluate_required,                         # a setting a switch needs first
        RequiredClear, required_clears,                      # a clear that switches it off
        Verdict, Problem, RoleFacts, StaticFacts, grant_url, # the answers and facts
        PermissionIncidents,                                 # runtime failures
        MentionRights, decide_mentions,                      # who a member's text may ping
        PERMISSION_BITS, BASELINE, bits_of, names_of, display, has,
    )

The bot side (imports discord.py, so it is NOT imported here)::

    from storage.permissions.discord_facts import GuildFacts, run_guarded, GuardResult
    from storage.permissions.guard import guarded, clear_incident, note_refusal, GuardRefused
    from storage.permissions.guard import clear_setting_incidents, clear_switched_off_incidents

``guard`` is ``run_guarded`` with the bot's seam manifest and incident store filled in
(2026-12-21).
"""

from .bits import (
    ALIASES,
    ALL_BITS,
    BASELINE,
    CANONICAL,
    CHANNEL_DISPLAY_NAMES,
    DISPLAY_NAMES,
    PERMISSION_BITS,
    bits_of,
    canonical,
    display,
    has,
    is_known,
    names_of,
    raw_has,
)
from .evaluate import (
    DANGEROUS_ROLE_PERMISSIONS,
    Facts,
    Problem,
    RequiredClear,
    RoleFacts,
    StaticFacts,
    Verdict,
    channel_permissions_text,
    declared_permissions,
    escape_markdown,
    active_locks,
    evaluate,
    evaluate_action,
    evaluate_locks,
    evaluate_pending,
    evaluate_required,
    evaluate_setting,
    evaluate_switch_on,
    evaluate_switch_path_on,
    evaluate_switch_ready,
    grant_url,
    is_reduction,
    locked_changes,
    join_permission_problems,
    refusal_text,
    required_clear_settings,
    required_clears,
    server_permission_text,
    server_permissions_text,
    setting_changed,
    switch_path_settings,
    switch_ready_causes,
    switch_ready_settings,
    switched_on_path,
    without_saved_causes,
    ReadyCause,
    READY_CAUSE_TEXTS,
)
from .incidents import PermissionIncidents, ProcessIncidents, incident_id
from .manifest import (
    LOCKED_TEXT,
    ChannelNeed,
    Feature,
    Manifest,
    ManifestError,
    Pending,
    Refusal,
    Required,
    RoleNeed,
    SettingsLock,
    Switch,
    has_value,
    ids_changed,
    read_ids,
    read_path,
)
from .mentions import (
    MAX_MENTION_IDS,
    MentionDecision,
    MentionRights,
    decide_mentions,
    mentions_in,
)

__all__ = [
    "ALIASES",
    "ALL_BITS",
    "BASELINE",
    "CANONICAL",
    "CHANNEL_DISPLAY_NAMES",
    "DISPLAY_NAMES",
    "PERMISSION_BITS",
    "bits_of",
    "canonical",
    "display",
    "has",
    "is_known",
    "names_of",
    "raw_has",
    "DANGEROUS_ROLE_PERMISSIONS",
    "Facts",
    "Problem",
    "RequiredClear",
    "RoleFacts",
    "StaticFacts",
    "Verdict",
    "channel_permissions_text",
    "declared_permissions",
    "escape_markdown",
    "active_locks",
    "evaluate",
    "evaluate_action",
    "evaluate_locks",
    "evaluate_pending",
    "evaluate_required",
    "evaluate_setting",
    "evaluate_switch_on",
    "evaluate_switch_path_on",
    "evaluate_switch_ready",
    "grant_url",
    "is_reduction",
    "locked_changes",
    "join_permission_problems",
    "refusal_text",
    "required_clear_settings",
    "required_clears",
    "server_permission_text",
    "server_permissions_text",
    "setting_changed",
    "switch_path_settings",
    "switch_ready_causes",
    "switch_ready_settings",
    "switched_on_path",
    "without_saved_causes",
    "ReadyCause",
    "READY_CAUSE_TEXTS",
    "PermissionIncidents",
    "ProcessIncidents",
    "incident_id",
    "LOCKED_TEXT",
    "ChannelNeed",
    "Feature",
    "Manifest",
    "ManifestError",
    "Pending",
    "Refusal",
    "Required",
    "RoleNeed",
    "SettingsLock",
    "Switch",
    "has_value",
    "ids_changed",
    "read_ids",
    "read_path",
    "MAX_MENTION_IDS",
    "MentionDecision",
    "MentionRights",
    "decide_mentions",
    "mentions_in",
]
