"""Stygian-Relay's permission manifest (bot-owned seam; template
``EmpireSystems/Settings/storage/permissions_reference.py``).

The one declaration of what the bot installs with and what each part of it needs from
Discord. The admin panel, the Add Rule wizard, the runtime guard
(``storage.permissions.guard``) and the dashboard all read it, so a need is written here once
(owner go 2026-12-29).

Two kinds of entry for a forwarding rule, on purpose:

- ``RULE_SOURCE`` and ``RULE_DESTINATION`` are what a PICKED channel is judged by: everything
  a rule uses. A new rule, or a changed channel, missing any of it is refused.
- ``FORWARDING_SOURCE`` and ``FORWARDING_DESTINATION`` are what the guard checks while the bot
  runs. The guard does not send while a required permission is missing, so the destination
  names only what Discord itself needs for a message. A missing Attach Files, Embed Links or
  Read Message History makes a copy poorer; it must never stop one.

Rules sit in a list in the settings document, so their channels have no setting path of their
own. The ``rules.*`` paths below only name which channel a need is about; nothing is stored
there, and a caller always hands the channel over (``evaluate_action`` / ``guarded``).

Nothing here imports discord, so the dashboard can import it.
"""

from __future__ import annotations

from ..permissions import ChannelNeed, Feature, Manifest, RoleNeed, Switch

#: What the bot asks for when it is invited (the Developer Portal's install set).
INSTALL = frozenset({
    "view_channel",
    "send_messages",
    "embed_links",
    "attach_files",
    "read_message_history",
})

#: ``INSTALL`` as the number the Developer Portal shows.
INSTALL_PERMISSIONS_VALUE = 117760

#: Settings paths. The two rule paths are names only (the module docstring).
SOURCE_CHANNEL = "rules.source_channel_id"
DESTINATION_CHANNEL = "rules.destination_channel_id"
LOG_CHANNEL_SETTING = "master_log_channel_id"
MANAGER_ROLE_SETTING = "manager_role_id"
FORWARDING_SWITCH = "features.forwarding_enabled"

# View Channel: messages arrive at all. Read Message History: a message with a link is read
# again until its preview is there; refused, the message is not forwarded.
_SOURCE_NEEDS = ("view_channel", "read_message_history")

# Send Messages posts the copy. Attach Files: attachments are uploaded again. Embed Links
# keeps link previews alive. Read Message History: a copy too long for one message replies to
# its own first part.
_DESTINATION_NEEDS = ("view_channel", "send_messages")
_DESTINATION_EXTRAS = ("attach_files", "embed_links", "read_message_history")

RULE_SOURCE = Feature(
    key="rule_source",
    label="Rule Source",
    channels=(ChannelNeed(setting=SOURCE_CHANNEL, perms=_SOURCE_NEEDS, label="Source channel"),),
)

RULE_DESTINATION = Feature(
    key="rule_destination",
    label="Rule Destination",
    channels=(ChannelNeed(setting=DESTINATION_CHANNEL,
                          perms=_DESTINATION_NEEDS + _DESTINATION_EXTRAS,
                          label="Destination channel"),),
)

# A missing switch reads as on, as everywhere else in the bot. Switching forwarding off closes
# the open failures of every rule: nothing runs, so nothing else would ever close them.
_FORWARDING_ON = Switch(FORWARDING_SWITCH, on=(True, "true", "on", 1, None))

FORWARDING_SOURCE = Feature(
    key="forwarding_source",
    # The only read the bot makes there is for a link's preview, so that is what fails.
    label="Messages with links",
    when=(_FORWARDING_ON,),
    runtime_only=True,
    per_target=True,
    target_kind="custom",
    channels=(ChannelNeed(setting=SOURCE_CHANNEL, perms=_SOURCE_NEEDS, label="Source channel"),),
)

FORWARDING_DESTINATION = Feature(
    key="forwarding_destination",
    label="Forwarding Rules - destination",
    when=(_FORWARDING_ON,),
    runtime_only=True,
    per_target=True,
    target_kind="custom",
    channels=(ChannelNeed(setting=DESTINATION_CHANNEL, perms=_DESTINATION_NEEDS,
                          optional=_DESTINATION_EXTRAS, label="Destination channel"),),
)

# Every message the bot posts here is an embed, and Discord refuses an embed without Embed
# Links, so picking the channel and posting in it need the same three.
LOG_CHANNEL = Feature(
    key="log_channel",
    label="Log Channel",
    channels=(ChannelNeed(setting=LOG_CHANNEL_SETTING,
                          perms=("view_channel", "send_messages", "embed_links"),
                          label="Log Channel"),),
)

# Full admin access to the panel and the dashboard. The bot never hands this role out.
MANAGER_ROLE = Feature(
    key="manager_role",
    label="Manager Role",
    roles=(RoleNeed(setting=MANAGER_ROLE_SETTING, use="grant_access", label="Manager Role"),),
)

#: The features whose failures are kept per rule: ``target`` is the rule's id.
RULE_FAILURE_FEATURES = (FORWARDING_SOURCE.key, FORWARDING_DESTINATION.key)

MANIFEST = Manifest(
    install=INSTALL,
    features={f.key: f for f in (
        RULE_SOURCE, RULE_DESTINATION, FORWARDING_SOURCE, FORWARDING_DESTINATION,
        LOG_CHANNEL, MANAGER_ROLE,
    )},
    # A saved channel never keeps forwarding or a rule from being switched on: what it lacks
    # is shown instead (owner ruling 2026-12-23, taken here 2026-12-29).
    saved_never_blocks=True,
)
