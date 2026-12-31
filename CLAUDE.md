# CLAUDE.md

Guidance for Claude Code (claude.ai/code) when working in this repository.

## Project Overview

**Stygian-Relay** (`relay`) is the Empire of Shadows **channel-to-channel message forwarder**.
It mirrors/forwards messages between channels (and across guilds) according to per-guild
**rules** with filtering (message types, keyword and length filters, author allow/deny lists, prefix/suffix). It is part of the larger
Empire of Shadows ecosystem (see the monorepo root `../../CLAUDE.md` and the engine masters in
`../../EmpireSystems/`).

- **Entry point:** `Relay.py` - loads `docker/.env` (+ `.env.local` override) → `storage.log`
  setup (+ email ErrorReporter on root) → signal handlers → `db_manager` init → health
  endpoint (**port 50013**) → Uptime Kuma status push (off unless `KUMA_PUSH_URL_BOT` is set)
  → `on_ready` (Database Attachment via `attach_databases` +
  `initialize_existing_guilds`, cog load, command sync, status).
- **Run locally:** `python Relay.py`  ·  **Docker:** `docker/stygian.sh` (joins `obsidian_grid`).
- **Console log colors** (engine feature, opt-in in `docker/.env`, fleet pass 2026-09-01):
  `LOG_COLOR=force` emits ANSI without a TTY so `docker compose logs` over SSH renders
  colored; `LOG_HIGHLIGHT=true` colors the `module:function:line` segment by FEATURE
  (this bot's logger names are in the fleet table in the engine master
  `storage_engine/log/factory.py`) and paints ids, durations, counts, `key=` labels and
  outcome words inside messages; `LOG_SOURCE_COLORS=keyword:color,...` overrides the
  table without code. Files and JSON stay plain. Stdlib `extra=` fields render as a
  trailing `| k=v` on every sink.

## Engine distribution: vendored, not installed

All four shared engines are **vendored copies** living in this repo (corrected 2026-08-24:
this section said "both" long after the runtime and dashboard engines joined). Relay does NOT
pip-install `EmpireSystems`; there is no engine entry in `requirements.txt` and no GitHub
fetch at build. This is deliberate - see the note at the bottom of this file.

| Master | Vendored into | Owner |
|---|---|---|
| `../../EmpireSystems/storage_engine/` | `storage/` (imported as `storage`) | master |
| `../../EmpireSystems/admin_engine/` | `admin/` (at the repo root) | master |
| `../../EmpireSystems/runtime_engine/` | `health_endpoint.py`, `status_push.py`, `startup/{phases,loader,presence}.py`, `utils/env.py` | master |
| `../../EmpireSystems/dashboard_engine/` | `dashboard/_engine/`, `dashboard/frontend/src/_engine/` | master |
| `../../EmpireSystems/storage_engine/bot_specific/relay/` | `storage/bot_specific/relay/` | master, relay only |
| - | `admin/settings/`, `storage/settings/`, `startup/{bot,sync}.py`, `dashboard/{config,db,app}.py` + `auth/`, `routers/`, `services/` | **relay** (the seam) |

Files carrying a `# VENDORED ... DO NOT EDIT HERE` banner are generated. **Never edit them.**
Edit the master in `../../EmpireSystems/` and re-run the sync tool; drift is caught by `--check`.

Engines live at the repo root with everything relay writes by hand grouped in a `settings/`
package inside each. (Corrected 2026-08-24: this section used to call relay "the pilot" and
claim the other five bots were frozen on a flat `commands/admin/` layout - false since the
fleet migrated; root-`admin/` + `settings/` seams are simply the ecosystem standard now.)

### Syncing

```bash
# from the monorepo root
python EmpireSystems/tools/sync_admin_engine.py     --check --bot relay
python EmpireSystems/tools/sync_storage_engine.py   --check --bot relay
python EmpireSystems/tools/sync_runtime_engine.py   --check --bot relay
python EmpireSystems/tools/sync_dashboard_engine.py --check --bot relay
```

Relay is now on the loguru `log/` engine (its old `storage/logging/` package is gone), so the
full storage engine syncs like any other bot - there is no `--scope` restriction and no
`LEGACY_LOGGING` guard for relay anymore.

## Layout

| Path | What it is |
|---|---|
| `Relay.py` | Main entrypoint (bot-named, PascalCase). |
| `startup/` | `bot.py` (instance/intents/token), `sync.py` (parallel+priority cog loader, command table), `phases.py` (startup metrics/summary). Canonical ecosystem startup package. |
| `commands/` | Relay's own slash-command cogs only: `common/`, `forward/`, `premium/`. Cog discovery is `COG_DIRECTORIES = ["commands", "admin"]`. `premium/` is the **entitlement-based premium cog** (Discord monetization: gateway events + a reconciliation safety net + interaction backfill, plus owner `/premium-admin grant` for manual grants). Public `/premium status` is global; the management commands are a separate **guild-scoped `/premium-admin` group** (registered only in `ADMIN_GUILD_IDS`, owner-gated; the cog syncs those guilds itself since the entrypoint only does a global `tree.sync()`). It is portable across bots - all data logic lives in the shared engine (`storage.premium`, the bot-agnostic `PremiumManager` promoted out of `bot_specific/relay/`; the relay singleton is wired in `bot_specific/relay/__init__.py`); the only per-bot file is the **`commands/premium/settings/` seam** (`config.py`: `APPLICATION_ID` + SKU->tier map + `ADMIN_GUILD_IDS`/`OWNER_IDS`). The old code-redemption model (`/premium-generate`/`/redeem`) is retired. |
| `admin/` | **Vendored `admin_engine`** (the shared `/admin panel`), at the repo root. `admin/settings/` is the bot-owned seam: `bindings.py`, `panel_configs.py`, `server_data.py` (Delete Server Data), and `forwarding_actions.py` (the Add-Rule wizard and the Forwarding Rules list with its Delete action; the section opens straight into the list). The Manager Role leaf is gated on Manage Server (`manage_guild_pre_check`, corrected 2026-09-13), and the seam handlers write no audit entries of their own - the engine audits every panel write (a deleted rule's entry holds its id and name, `list_action_audit_value`); `bindings.audit_log_entry` files the Forwarding Rules section under category `rules`. Branding text + tier resolution are inlined in `bindings.py` (valid variant - the engine reads them through the bindings seam, so there is no separate `panel_branding.py` / `role_auth.py`). The panel is **ADMIN-ONLY**: `bindings.resolve_panel_role` returns exactly `"admin"` or `"none"` (Administrator / Manage Server, or the configured `manager_role_id`). There is no Mod tier, no `MOD_ALLOWED_CATEGORIES` binding, and no `PanelNode.mod_allowed` flags in relay's tree; `manager_role_id` is a **full delegation** of admin access (relay's equivalent of the fleet's Panel Access Roles), never a limited tier. (The engine's mod machinery was stripped from the masters fleet-wide on 2026-08-06 - `PanelNode.mod_allowed` and `MOD_ALLOWED_CATEGORIES` no longer exist anywhere, so do not go looking for them.) `admin/admin_cog.py` is the only `def setup(...)` under `admin/`, so discovery picks up exactly it. |
| `storage/` | **Vendored `storage_engine`**. `storage/settings/` is the bot-owned seam: `bindings.py`, `collections.py` (the collection registry plus the concrete `DatabaseManager` and the shared `db_manager`), `user_preferences.py` (members' privacy choices, read on the forwarding path), and `permissions.py` / `incidents.py` (the permission manifest and the store of open failures, 2026-12-29). (Corrected 2026-09-13: this row named `define_collections.py` and `manager.py`, which no longer exist.) The bespoke `database/` package it replaced is gone; `database_properties.py` is gone too - the engine base builds the per-collection accessor map (`db_manager.<key>`) itself. Change watchers (2026-12-05): `WATCHED_COLLECTIONS` = `guild_settings` + `user_preferences`; with a live change stream a dashboard save drops the engine's cached settings at once and a listener in `user_preferences.py` empties the privacy cache. `guild_settings.watch_ignore_fields = ("lifetime_forwarded",)` so the forwarder's own counter bump drops nothing. Without a replica set the engine logs one warning, retries in the background, and the TTLs apply. |
| `storage/bot_specific/relay/` | Relay's domain layer - **master-owned**, authored in `../../EmpireSystems/storage_engine/bot_specific/relay/` and vendored here. Grouped by feature: `guild/` (`guild_manager.py`, `constants.py`), `forwarding/` (`rule_schema.py`), `audit/` (`writer.py`), plus flat `exceptions.py` / `utils.py` (plumbing, deliberately not directories). Reaches Mongo through the engine's pymongo connection. Import the singletons from the facade: `from storage.bot_specific.relay import db_manager, guild_manager, audit_log, premium_manager`. Entitlement-backed premium was **promoted out of here into the shared engine** (`storage.premium` - bot-agnostic `PremiumManager` + `PremiumState`, DB name injected); this package's `__init__.py` still wires the relay-specific singleton (`db_name="discord_forwarding_bot"`, opt-in `premium_subscriptions` legacy migration, and the premium-cache-invalidation hook into `GuildManager`). |
| `logger/` | Bot-owned email `ErrorReporter` add-on (`error_reporter.py`, `email_templates.py`, `reporting_types.py`) - the survivor of the old logging package; wired onto the root logger in `Relay.py` (ERROR+ → email). Structured logging comes from the vendored loguru `storage.log`; `Relay.py` calls `setup_application_logging` (loguru sinks + stdlib→loguru intercept on root) and then hangs the email `ReportingHandler` off root, so an ERROR renders once via loguru and is queued for email. |
| `status/` | Presence / idle rotation. |
| `dashboard/` | FastAPI backend (`routers/`, `services/`, `auth/`) + React/Vite SPA (`frontend/`). Standalone process; from the bot's `storage/` package it imports only what needs neither discord.py nor a database: `storage.log`, `storage.permissions` and `storage.settings.permissions` (corrected 2026-12-29; the image has no discord.py, pinned by `test_permission_dashboard_2026_12_29.py`). Access is **admin-only** and mirrors the bot: `dashboard/auth/panel_role.py` resolves exactly `"admin"` or `"none"` from live MANAGE_GUILD or the delegated `manager_role_id`, and `require_panel_access` 403s anything else. |
| `docker/` | Dockerfile, docker-compose, `.env(.local)`, `stygian.sh`. |

## What is and isn't yours

Only `admin/settings/` and `storage/settings/` are relay's to edit. Everything else in those two
directories is generated - the engine (from `ENGINE_FILES`) and relay's own domain layer (from
`bot_specific/relay/`). That is the point of the split: hand-written and generated code no longer
interleave.

To change relay's domain logic (`guild_manager`, `rule_schema`, `audit`, …) edit the **master** at
`../../EmpireSystems/storage_engine/bot_specific/relay/` and re-vendor. Editing the copy here is
what `--check` reports as drift; a file here that the master lacks is reported as `[ORPHAN]`.

## Standardization status (ecosystem audit)

Relay is aligned to the ecosystem standard (`../../audit/STANDARD.md`), and is the **pilot** for
the root-`admin/` + `settings/`-seam layout. **Done:** `startup/` package, `Relay.py` entrypoint,
dead `cogs/` removed, lowercase `context/`, this `CLAUDE.md`, the **storage migration** (the
bespoke `database/` retired in favour of the shared engine), the **dashboard** (FastAPI +
React/Vite), the **layout migration** (engines at the repo root, seams grouped in `settings/`,
domain layer moved into the master under `bot_specific/relay/<feature>/`), and the **loguru
migration** (the pre-loguru `storage/logging/` package retired for the master's loguru `log/`;
`Relay.py`'s hand-built logging replaced with `setup_application_logging`, `database_properties.py`
dropped, and relay removed from the tool's `LEGACY_LOGGING` set).

## Why vendored and not pip-installed

(This is the **ecosystem-wide** decision of 2026-07-31 - vendoring is the permanent model for
every bot, not a relay-local call. Relay's history below is simply where it was first proven.)

Relay briefly ran on `EmpireSystems` as an installed package (`pip install
EmpireSystems[admin,discord] @ git+https://github.com/...@dev`). That was **reverted deliberately**
- it added complexity without paying for itself at this stage:

- `docker/Dockerfile` clones Stygian-Relay standalone, so the engine had to be fetched from a
  second GitHub repo at build time.
- Builds tracked an unpinned `@dev` branch, so they were not reproducible.
- Any engine change required a push to EmpireSystems before relay could build.

Do **not** reintroduce the installed-package model here without a deliberate decision. The rest of
the fleet is vendored; relay matches it.

## Conventions

- Async/await throughout; structured logging (`storage.log` - loguru engine); graceful shutdown (signal handlers).
- MongoDB via the vendored `storage_engine` (`db_manager`); relay's domain logic lives in `storage/bot_specific/relay/`.
- Health endpoint on `:50013`. All services share the external `obsidian_grid` Docker network.
- **Uptime Kuma push monitors** (wired 2026-11-21, copied from TheCodex). Each process pushes its
  OWN monitor every 30 s through the vendored `status_push.py`: the bot from `Relay.py` with
  `KUMA_PUSH_URL_BOT` (verdict = `health_endpoint.status_verdict`, ping = gateway latency), the
  dashboard from its lifespan with `KUMA_PUSH_URL_DASHBOARD` (verdict = `_status_verdict` in
  `dashboard/app.py`, same `_check()` as its `/health`, ping = relay DB round trip). Both vars
  live in `docker/.env`; unset means off. Both processes stop the pusher BEFORE closing the
  databases, or every redeploy would push "Database unavailable" to the public page. Push
  messages are public: plain words only.
- **Dashboard saves check against the server being configured** (2026-11-21, fleet rule). A
  CHANGED rule source, same-server rule destination or log channel must be in this server's
  channel list (`discord_cache.guild_channels_raw`), failing CLOSED when the list cannot be read;
  it must also be a kind the panel offers (rules: text + announcement, `_TEXTLIKE_TYPES`; log
  channel: text + announcement too since 2026-12-04, because only the bot posts there). A
  NEWLY set or changed role (the manager role, an added author-filter role) must be in this
  server's role list (`discord_cache.guild_roles_raw`), and that lookup FAILS CLOSED too (owner
  ruling 2026-12-20, replacing the 2026-09-14 fail-open for roles): an unreadable list is a 503
  "Could not check that role against this server's role list. Try again in a moment." A role
  already stored and left unchanged is never judged again. The bot-permission lookups (log
  channel, rule ends) still fail open. A cross-server destination is by design and is authorized by the
  destination server's `inbound_allowed_guilds` (dashboard at save time, `forward.py` on every
  message against the channel's real server); the bot's global `bot.get_channel` for rule
  destinations is deliberate for that reason. Whether the destination channel is in that
  server ALSO fails closed (owner ruling 2026-11-21): an unreadable listing of that server is a
  503 "try again". The Manager Role refuses @everyone (always, no lookup needed) and
  integration-managed roles, on the dashboard (from the role list, so it fails closed with
  the lookup) and in the panel; since 2026-12-29 both sides are the permission manifest's
  `manager_role` feature.
  Changing the Manager Role on the dashboard needs Manage Server itself, asked fresh, and
  only when the stored role really changes (a re-save of the same role passes). The inbound
  allowlist is capped at the panel text
  box (`INBOUND_TEXT_MAX`, 2000 characters joined) so the panel screen always opens.
- **Access is checked again before every change, not only at open** (2026-12-20, fleet
  change). A press on a panel session view is checked by the session
  (`PanelSession.register_view` -> `auth.ensure_panel_access`); an engine form checks in its
  own `on_submit`. The only bot-owned screens are the Add Rule wizard's
  (`admin/settings/forwarding_actions.py`), all drawn through `AddRuleFlow._render`, which
  binds them with `cog._rebind_session_view(ctx.session, view)`; its name box is the engine's
  `PanelInputModal`. No bot-owned admin file has a form. `/help` asks
  `bindings.resolve_panel_role` on open AND on every category pick
  (`HelpCommands._is_admin`), failing closed. The dashboard twin: every write route (rules
  POST/PUT/DELETE/PATCH toggle, config PUT) calls `require_panel_access(session, guild_id,
  fresh=True)` inline (never via `Depends`, or `fresh` would become a query parameter);
  reads keep the 60 s cache. `GET /api/guilds` reads the bot's server list through the
  dashboard engine's `bot_guild_ids_for_session` (2026-12-24, as TheCodex and TheHost): a list
  never more than about 15 s old, so a server the bot was removed from stops showing within
  that, plus every server the user holds Manage Server on that the list lacks and Discord
  confirms the bot is in (up to 5 asked per call, `?prefer=<id>` first). The plain cache
  (`routers/dashboard.py::_fetch_bot_guild_ids`, the route file's own 300 s copy is gone) is
  still what the other readers use; the Dashboard, Overview and Settings pages
  reload the list on returning to the tab (`useRefetchOnReturn`), and `App.tsx` renders
  `<RefreshGuildsOnReturn />` once inside the `GuildProvider` (nothing reads the provider's
  `loading`). Pinned by `test_panel_access_recheck.py`, whose tree pins fail on a new
  bot-owned admin file, an unbound bot-owned screen, a panel form without the check, or a
  write route not asking fresh.
- **One permission list: `storage/settings/permissions.py`** (2026-12-29; replaced the lists in
  the wizard, the panel tree and both dashboard routers). The panel, the wizard, the runtime guard
  and the dashboard all read its `MANIFEST`; never write a second list. `rule_source` /
  `rule_destination` judge a PICKED channel by everything a rule uses and refuse it.
  `forwarding_source` / `forwarding_destination` are what the guard checks while running: the
  guard does not send while a REQUIRED permission is missing, so the destination requires only
  View Channel and Send Messages and the other three are optional. Never move one of them to
  required: it would stop copies that go out today. `log_channel` and `manager_role` are the
  settings on Core, whose page re-checks the stored log channel on every draw (nothing is
  refused by that).
- **A rule's failure is kept per rule and side** in `PermissionIncidents` (registry key
  `permission_incidents`, no member data, no migration), always under the server that OWNS the
  rule: every rule call of `guarded` / `clear_incident` passes `target=rule_id` and
  `record_guild=message.guild`, same-server rules too, or a cross-server failure would land in the
  destination's server and show it another server's rule. `process_rule` clears the destination
  side only after a copy landed (`clear_on_success=False`, then `clear_incident`); the source side
  (whose one failure is a refused re-read: the message is still copied as the gateway delivered it,
  owner ruling 2026-12-29, so only its link preview can be missing; the texts say so)
  is cleared by a successful re-read, or by any message once the cached permissions suffice. A
  failure in a destination server that withdrew its inbound consent is taken back at once, and
  the dashboard does not judge that side. All writes on this path are
  deferred (`defer_incidents=True`) and `Relay.py` drains them after the bot closed and before the
  database closes. A destination server the bot left records nothing (the old strike stays). The hourly sweep
  (`RECONCILE_SOURCES`) reads both server fields, so a delete that was lost is made up for.
  A record closes when the side works again, when the rule is deleted (panel, dashboard), when
  that side's channel changes (dashboard) or is deleted in Discord, and when Message Forwarding is
  switched off; a pause, by hand or after 20 strikes, keeps it, because the permission is still
  missing. The dashboard closes through `dashboard/services/rule_permissions.py`, never through
  `storage/settings/incidents.py::close_rule_incidents` (that one needs discord.py).
- **Where failures show.** The engine draws permission notices on menus only and Forwarding Rules
  is a list, so the list marks the failing rules in its own lines (`rule_failure_notes`) and
  **Feature Toggles** draws the reasons and Grant buttons (`permission_incident_features`).
  Both pages were measured with 40 rules failing on both sides at the longest names; the margins
  are small (39 of 40 components on Feature Toggles with a picker open), so
  `test_permission_panel_2026_12_29.py` measures them again: run it before adding anything to
  either page, and before lowering `max_rules_premium` (at 15 the list page can pass the limit). That is also why a rule's name is cut to 40 characters in the notices and a long
  inbound allowlist is counted, not printed. Resume exists on the dashboard only; it never refuses
  for a permission and answers `permission_warnings`, which since 2026-12-30 also names a channel
  Discord's list no longer holds (`GONE_MESSAGE`; the list is read again first, and an unreadable
  list never reads as a deletion; an old rule with no stored `destination_guild_id` says nothing
  about its destination, and a dashboard edit that keeps its channel does not store a server for it:
  its next copy stores the real one).
- **No role is handed out to members.** The only role the bot assigns is the premium role,
  synced to the guild OWNER only (`commands/premium/cog.py::_sync_roles`), which the owner ruled
  out of the fleet's dangerous-role rule (2026-11-21). The Manager Role is a gating role. So the
  engine's dangerous-permission refusal (`admin/permission_checks.py`) has no relay node to apply
  to; a future role the bot hands out must set `requires_role_manage=True` and check again at
  the moment of giving.
- **Leaving a server deletes its data at once, no grace window.** `startup/bot.py::on_guild_remove`
  runs `purge_guild_data`, the ONE delete path (2026-12-09): `guild_manager.remove_guild_data`
  (settings doc + `user_permissions`; since 2026-12-09 it returns False when the settings doc is
  still stored, because the engine store's `delete` returns False both for "nothing there" and
  for a swallowed failure, and only the former is a success), a second `find_one` of its own
  proving the settings doc is really gone, `remove_usage_records` (drops
  the unwritten usage counts via `UsageCounter.forget`, deletes `usage_daily` rows, otherwise kept
  400 days by their TTL, and the `guild_directory` record), `remove_permission_records` (its own
  open permission failures and, by `forget_failures_in`, those other servers' rules hold about it,
  after waiting for pending writes; a refusal that arrives after the bot left is taken back by
  `storage/settings/incidents.py::forget_if_left`, which every `guarded` call here is followed by), `SHORT_LIVED_COLLECTIONS`
  (`daily_counters`, `runtime_state`), and the Forwarding cog's per-server maps. All STRING-keyed,
  every step isolated (type-only logs), the bot back in the server stops it before the next step.
  An unfinished live purge leaves a `PendingGuildPurges` record due now (`_keep_for_retry`).
  Kept by policy: `message_logs` / `denial_counters` (90 d TTL), `audit_logs` (365 d),
  `entitlements` / `premium_state` / `premium_subscriptions` (purchases), `user_preferences`.
- **Delete Server Data** (2026-12-30, `admin/settings/server_data.py`, alone under the panel's
  Danger Zone line): the engine's `scoped_guild_action`, Manage Server only, typed server id, one
  audit entry. Its runner is `startup/bot.py::reset_guild_data`: the purge's own steps for a server
  the bot is still in, minus today's row of `RESET_KEEPS_TODAY` (`daily_counters`: deleting
  today's count would let a busy server start its daily limit over), then the default settings and the directory row are
  written again. **A new collection holding a server's data goes in the purge AND here** (add it to
  `SHORT_LIVED_COLLECTIONS` or one of the shared `remove_*` helpers, which both use). Not limited to
  the production application, as in TheCodex: a person of that server asked for it. A premium-lapse
  record goes with the settings; its end comes back from the audit entry. Pinned by
  `test_delete_server_data_2026_12_30.py`.
- **Create buttons on the dashboard** (`dashboard/routers/discord_objects.py`, 2026-12-30): the
  engine's routes (`_engine/create_routes.py`, `make_create_router`), behind the settings save's gate
  (`panel_writer`, asked fresh), 10 a minute per IP, one history entry each (`create_role`,
  `create_channel`). They save nothing. Text channels only; a
  role is never mentionable. The create drops this dashboard's own lists too
  (`routers/dashboard.py::forget_listings`). `usePageCreator` serves both pages; the author-filter
  role pickers pass `allowCreate={false}`. Pinned by `test_dashboard_create_buttons_2026_12_30.py`.
- **A removal the bot never saw, and leftovers, get 48 hours** (owner decisions 2026-12-09).
  `commands/common/guild_purge.py` (auto-loaded cog; `startup/bot.py` must never import it)
  waits for `is_ready()` AND `bot._init_done`, then hourly: distinct server ids over
  `guild_settings`, `guild_directory` (left rows too), `usage_daily` and `permission_incidents`
  (`guild_id` and `failed_in`), all indexed; every
  valid id the bot is not in (`bot.guilds`, unavailable servers counted as in; an empty list
  judges nothing gone) with no record gets one due `RECONCILED_PURGE_GRACE_SECONDS` (48 h) from
  detection, never an immediate delete (`RECONCILE_MAX_NEW_PER_RUN` 100 per sweep). Then due
  records: cache, then `fetch_guild` (only NotFound/Forbidden is gone; any other error waits),
  then `purge_guild_data(gid, purge_at=...)`, which deletes the record LAST and only if it
  still holds that date (`PURGE_MAX_PER_RUN` 50). The store is `storage/settings/pending_purges.py`
  (`PendingGuildPurges`, unique `guild_id`, no TTL; `tombstone` keeps the earlier date via
  `$min`); `on_guild_join` clears it. `valid_guild_id` guards every id before any filter; a
  malformed record is dropped by `_id`. Note `get_guild_settings` recreates a default settings
  doc for any guild it is asked about, so a departed server can reappear; the next sweep
  records it again. The premium-lapse notice therefore reads with the master's
  `find_guild_settings` (never creates), so a kept premium record cannot bring a purged
  server back in an endless purge cycle. Pinned by `test_departed_server_purge.py`.
- **Only the production application reconciles or purges** (addendum 2026-12-09). "The bot
  left" comes from the guild cache and `fetch_guild`, which answer for whichever application
  is logged in; a development bot pointed at the production database is in none of its
  servers and would otherwise purge every community 48 h later. So
  `storage/settings/production_app.py` holds `PRODUCTION_APPLICATION_ID` (a CONSTANT, the
  `client_id` of the README invite; deliberately not the env-read premium `APPLICATION_ID`)
  and `owns_stored_data(bot)` (True only when `bot.application_id` equals it; None anywhere
  refuses; one warning per process). It gates `GuildPurge.reconcile`, `GuildPurge.run_due`
  and every call of `purge_guild_data` (checked first, with or without `purge_at`; a
  refusal deletes nothing, writes no record and returns False); called with `purge_at` it
  also re-reads the record first and deletes nothing unless it still holds that date. The LIVE paths are gated too (final
  review 2026-12-09): a development bot can be invited to a production server and removed
  from it while the production bot stays, so a non-production `on_guild_remove` deletes
  nothing and writes no retry record (one log line), and a non-production `on_guild_join`
  clears no record (a dev bot joining a server production has LEFT would cancel production's
  purge). The production bot's own removal still deletes at once and its own join still
  clears. A development bot therefore never purges anything, not even its own test server.
  The hourly `run_due` cancels a record of a server the bot is in whenever it sees one, due
  or not (the `get_guild` check comes before the due check). Neither bot constructor may
  pass `application_id=`: discord.py would then report that value instead of the logged-in
  application's. The same guard covers every `guild_directory` write in
  `commands/common/usage_tracking.py` (2026-12-09): the ready sync and the hourly refresh
  both mark every server missing from this application's list as left, so another process
  skips them (the refresh fetches nothing), and the join, rename and leave writes too; its
  directory stays empty. Usage counts are recorded by any application.
- **A command that DOES something is counted where it succeeded, never on completion**
  (owner rulings 2026-12-09). `commands/common/usage_tracking.py`'s maps hold only the views
  and panels (`/help`, `/privacy`, `/admin panel` with its rule wizard, `/premium status`),
  which keep their press counts. Every `/premium-admin` command is in
  `SUCCESS_COUNTED_COMMANDS` and calls `record_success(interaction, "premium", metric)` in
  `commands/premium/cog.py` once it took effect: `granted`, `revoked` (only when a manual
  grant was removed), `reconciled` (only when something was added, updated or expired),
  `test_granted`, `test_revoked`, and the owner views `health_viewed` / `grants_listed`
  once an owner has the answer; a refusal or a no-op counts nothing. A command whose
  refusal is decided inside its own body (not by an `app_commands` check) completes
  normally, so it can never stay on the completion map. `record_success` sets `event` only when the interaction
  itself is not already counted. Every new metric needs a label in
  `dashboard/frontend/src/components/staff/featureLabels.ts` (looked up by metric alone).
  `test_usage_success_counts.py` lists every registered command and fails on a new one.
- **In-bot artwork goes out through `utils/assets.py` only** (wired 2026-12-09). Every
  picture in `assets/relay/` is a square crest, so it is an embed's thumbnail or the
  accessory beside a Components v2 notice's first text, as on `/help` (whose
  `assets/help_*` crests stay in `commands/help/`). Each picture is an `ART_*` constant;
  `send_with_art(send, ART_X, build, can_attach=...)` sends it: `relay_active.gif` "Rule
  created" and `relay_error.png` the channel refusals ("Cannot use / watch that channel", "No
  writable channels") and `relay_limit.png` "Rule limit reached", all in
  `admin/settings/forwarding_actions.py` (`_send_art_notice`); `relay_paused.png` the
  auto-pause notice (`forward.py` `_auto_deactivate_rule`); `relay_limit.png` "Premium has
  ended" (`premium_lapse.py` `_post_to_log_channel`); `relay_premium.png` `/premium status`.
  `privacy_shield.png` (`PrivacyPanelConfig.picture`, `commands/privacy/privacy_cog.py`) is
  set as `relay_picture(ART_PRIVACY)`, a callable returning the path or None when the file is
  missing; the vendored admin engine draws it and owns its Attach Files / DM / refusal /
  replace / remove handling, uploading the file with each draw of a pictured screen.
  `relay_allowlist.png` was deleted 2026-12-09 (owner ruling): a `modal_input` node reached
  only from a dropdown never draws its own screen, so no member could ever see it. Fallback
  rule (for `send_with_art`): without Attach Files (`interaction_can_attach` /
  `channel_can_attach`), with the file missing (`relay_asset` / `relay_art_file` return
  None), or when Discord refuses the send WITH the file with any 4xx (a 4xx is answered
  before the message exists, so this never double-posts; one warning with status and code
  for anything but 403 / 413 / 40005), the message is sent once more exactly as `build()`
  made it, without art; a 5xx or non-HTTP failure is raised and never retried, and any
  failure of the plain send is raised, so the lapse notice's 403 / 404 = "nowhere" still
  holds for a channel that refuses even the plain post. A fresh `discord.File` per send. Upload once: every `send_with_art` message
  is a new message never edited; an edit WITHOUT `attachments=` keeps what the message has (no
  re-upload), and `attachments=[new_file]` replaces the whole list (a different picture
  replaces, never stacks) - checked in discord.py 2.7.1 for `message.edit` /
  `edit_original_response` and `interaction.response.edit_message`. A forwarded copy of a
  member's message never carries art. The Daily Limit Notice is plain text, so it has no
  thumbnail slot and carries none. `test_relay_art.py` pins all of it and fails on a picture
  in `assets/relay/` that no message uses.
- **Holiday artwork** (`utils/holiday_art.py`, 2026-12-17, after TheCodex, TheDecree and
  ImperialReminder). Every picture has a Halloween, Christmas and New Year version at
  `assets/holidays/<halloween|christmas|newyears>/<the standard path>`, same file names.
  The calendar: Halloween all of October, Christmas December 1 to 25, New Year December 26
  to January 3, standard from January 4, by the date in the fixed `HOLIDAY_TIMEZONE`
  (`America/Chicago`). The per-server switch is `features.holiday_art_enabled` on the
  settings document (missing = on, unreadable = on, no migration), set from the panel's
  top-level **Holiday Artwork** leaf (`HOLIDAY_ART_NODE` in `admin/settings/panel_configs.py`).
  It is read with `find_guild_settings`, never `get_guild_settings`, so a picture can never
  create a settings document for a departed server; the panel save calls
  `get_guild_settings` first because `update_guild_settings` only updates an existing
  document. `bindings.audit_log_entry` records its saves as bools (the dashboard's Change
  history reads `new_value` as on/off and has a sentence for key `holiday_art`). The
  dashboard has the same switch since 2026-12-30 (Server settings, Holiday Artwork); its settings
  PUT refuses any `features` key but its three (`FEATURE_KEYS`). Everything goes through `holiday_for_guild(guild_id)`:
  `send_with_art(..., guild_id=)` (every call passes it; a test fails on one that does not),
  `relay_picture(name)` is now an ASYNC callable taking the server id, which the vendored
  admin engine calls through `resolve_picture_for(source, interaction)`, and `/help` asks on
  open and on every category pick (`RelayHelpView(holiday=)`, files through
  `assets.art_path`). A missing holiday file falls back to the standard one and uploads
  always carry the standard file name. The suite pins "now" to the standard set in
  `conftest.py`. Pinned by `test_holiday_art.py`.
- **The bot's own avatar and banner follow the same calendar**
  (`commands/common/profile_art.py`, auto-loaded cog), for every server at once: a profile
  is not per server, so the switch plays no part. It checks at start and hourly and calls
  `bot.user.edit` ONLY when the wanted files' content hashes differ from what it last
  applied, stored per application in `discord_forwarding_bot.ProfileArt` (registry key
  `profile_art`; no server or member data, so no purge step touches it; keyed by application
  id, so a development bot never touches production's record). GIFs first, the PNGs once if
  Discord answers 4xx; a failure records nothing and the next check retries; an unreadable
  record leaves the profile alone. A picture uploaded by hand in the Developer Portal stays
  until the wanted set next changes. `HOLIDAY_PROFILE_ART=off` in `docker/.env` stops the
  cog touching the profile. The dashboard's favicon and bot avatar follow the same calendar (see below). Pinned by
  `test_profile_art.py`.

## Forwarding switch, audit categories, migrations (2026-09-13)

- `features.forwarding_enabled` is the one master switch: the forwarder, the panel and the
  dashboard all read and write it, and a missing key means ON everywhere. Since 2026-12-04 a
  cross-server copy also honours the DESTINATION server's switch: off means the copy is
  skipped, with no broken-rule strike and no daily-limit charge. The old top-level
  `is_enabled` field is no longer read or written by anything (older documents may still
  carry it).
- Audit categories: `rules` for anything about a rule (wizard create, panel delete, bot
  auto-pause, dashboard edits), `settings` for server settings, `premium` for grants. The
  dashboard's Change history filters on these.
- Relay's migrations live in `../../TestsAndMigrations/Stygian-Relay/migrations/scripts/`
  (dry run by default, `--apply`, `--rollback <backup>`; run from that folder with
  `python -m migrations.scripts.<name>`).

## Daily limit, premium lapse, runtime config (2026-12-04)

- **The daily limit is reserved before sending.** `forward.py` calls
  `guild_manager.reserve_daily_slots(gid, n_accepted_rules, daily_limit)`: a conditional `$inc`
  on `daily_counters` that only matches while `count + take <= limit` (partial grants when
  fewer are left, never an upsert; a missing day doc is seeded by `get_daily_message_count`
  first). Rules are served in stored order (creation order) until the grant runs out; unused
  slots go back through `release_daily_slots` in a `finally`. `log_forwarded_messages` no longer
  touches `daily_counters` - counting there too would charge every copy twice. Each log entry
  carries `charged_day` (the UTC day whose allowance paid for it), and the first-of-day seed
  skips entries charged to another day, so a copy reserved before midnight and logged after
  it is not charged to both days (entries without the field count by `forwarded_at`). The
  stored count can only exceed the limit when that seed already does (for example a premium
  server that lapsed mid-day). The reservation and the refund run under `asyncio.shield`: a
  message cancelled mid-write still gets its granted slots handed back. Running out of
  reservation attempts returns `exhausted=True`; `forward.py` then skips the message with a
  warning, posting no notice and counting no denial. The Daily Limit Notice is posted only
  after the copies were sent, refunded and logged, and its send swallows every error.
- **Premium is checked at use time; nothing is switched off when it lapses** (owner ruling
  2026-12-05, replacing the 2026-12-04 switch-off design, which never shipped). A lapsed
  server's rules and settings are never written. `guild_manager.get_guild_limits(gid,
  settings=...)` returns two rule caps: `max_rules` (how many may be switched ON - paid
  premium only, so the grace never lets more on; `add_rule`, the panel wizard and the
  dashboard's create gate on it) and `run_max_rules` (how many active rules FORWARD now, or
  None for no run-time cap). Switching an existing rule on (`update_rule` on both sides) is
  gated by `switch_on_gate`, a `$expr` evaluated inside the write: it matches when the rule
  is ALREADY on as stored (an edit, never refused; the rule editor always sends `is_active`)
  or the OTHER active rules are under `max_rules`, so only a real off -> on change is gated
  and two saves cannot race past it. `run_max_rules` applies only to a server with premium
  HISTORY (`PremiumAccess.capped`): the premium cap while paid or in grace, else the free
  cap. A server that never had premium, and an unreadable premium state, have no run-time
  cap: everything stored as on forwards (owner ruling 2026-12-05: never-premium servers are
  only blocked from switching on). `daily_limit` and the branding check
  (`get_premium_access(...).active`) use the same effective state. `forward.py` serves only
  `rules_within_cap(rules, run_max_rules)`: the oldest active rules by `created_at` (a rule
  without one counts as oldest, ties by stored order); `rules_beyond_cap` is the rest. The
  dashboard mirrors the decision in `dashboard/services/premium.py` (`premium_access`,
  `premium_rule_notices`, its own `PREMIUM_LAPSE_GRACE_DAYS` copy) and a test pins both
  sides to the same answers, including the exact instant the grace ends.
- **What premium is decided from.** `premium_reading_from(state_doc, records, now)` reads
  the `premium_state` doc and the guild's `entitlements` records into `{flagged, expires_at,
  history, ended_at, live, live_until, latest_grant}`, cached as one value in
  `premium_cache`; `premium_access_from(reading, lapse, now_ts)` decides at use time. Paid =
  the state flagged and unexpired, OR a live record (not deleted, not used up, started, its
  `ends_at` not passed), so a stale `premium_state` (a recompute that failed after the
  upsert) never caps or brands a paying server; a deleted, used-up, ended or not-yet-started
  record never grants. History = an entitlement record that ACTUALLY granted premium for
  some time, or a state flagged premium; a `premium_state` doc saying NOT premium is not
  evidence (`recompute_state` upserts one for any scope). `granted_span(record, now)` (bot)
  / `_granted_span` (dashboard) judge it by the engine's own rule (`premium/state.py`
  `entitlement_is_active`) over the record's life: start = `starts_at` but never before
  `first_seen_at` (the engine writes it on every insert; a record with no `starts_at`, such
  as a Discord test entitlement, started when first stored; with neither the start is
  unknown: history, but it opens no new episode); end = the earliest of its passed
  `ends_at` and its removal (the engine's set-once `deleted_at`, else `swept_at` /
  `last_updated_at`). It never granted when not started, or ended at or before its start
  (removed before it started, stored already removed): such a server is never-premium. A
  used-up (consumed) record never granted, whenever it was used up (decided 2026-12-05):
  relay uses a consumable up right after recording it (`commands/premium/cog.py`
  `_maybe_consume`) and grants nothing in exchange, and judging it by `consumed_at` made a
  use in the same second "never premium" but one a second later a lapse with a grace and a
  notice. While unused it is live, so the server is premium for that moment (state.py). An
  unmapped SKU (tier "unknown") grants like any other. `ended_at` = the latest end over the
  granting records and the state's own expiry once passed. `latest_grant` = the latest
  `granted_until` over the records: a record's end when firm (its `ends_at` or set-once
  `deleted_at`), else its start (a removal known only from re-stampable `swept_at` /
  `last_updated_at` proves only the start). An episode is premium granted again after the
  recorded end, however it shows: a later start, or the SAME record renewed (its `ends_at`
  moved later, or live again and removed later with a new `deleted_at`); a re-stamp of a
  record that already ended moves neither, so it opens nothing. The lapse record's
  `ended_at` caps the end (min) and stands in when no end exists, but only within the same
  episode: `lapse_end_in_episode` ignores an end before `latest_grant`.
  Every plan label and tier shown comes from the same reading: `premium_plan_from` /
  `guild_manager.get_premium_plan` on the bot (`/premium status`, the panel's premium
  description) and `premium_plan` on the dashboard (`get_premium_status`, so the Plan page
  and the overview chip), pinned to each other by a test. Premium exactly when
  `PremiumAccess.premium`; by the stored state it shows the state's tiers and expiry, by a
  live record alone that record's `tier`, else `PREMIUM_TIER_LABEL` ("premium"), and its
  end. Never "free" while premium.
- **The grace and the one notice per lapse.** Grace is `PREMIUM_LAPSE_GRACE_DAYS` (3) in the
  master `guild/constants.py`, from `ended_at`: in grace while `now < ended_at + 3 days`. So
  neither a restart nor kicking and re-inviting the bot (which deletes the settings document)
  restarts it, and a premium that ended long ago gets no fresh grace. State is
  `guild_settings.premium_lapse` (`first_seen_at`, `ended_at` = the earliest end seen this
  episode and only ever lowered, `history_claim_at`, `settled_at`; Unix seconds, no TTL),
  written only by `check_premium_lapse` (every write conditional on what it read; a record
  from an earlier episode is replaced) and removed when premium returns. `settled_at` is
  set once the grace is over and the history entry is written. The sweep reads only what
  CHANGED (2026-12-05): `PremiumLapse.sweep` keeps a mark in `bot_settings` (`_id`
  `PREMIUM_SWEEP_MARK_ID`: `since` = the previous run's start less
  `PREMIUM_SWEEP_OVERLAP_SECONDS` (300), plus `retry` = servers whose check raised),
  saved only after every candidate was checked. With a mark,
  `find_premium_lapse_candidates(now, since=...)` returns the unsettled lapse records, the
  `premium_state` docs rewritten after `since` that are not premium now, states whose
  `expires_at` fell in `(since, now]`, entitlement records whose `ends_at` fell in it or
  that were removed (`last_updated_at`) after `since` (for a state a failed
  recompute left stale), and settings documents created after `since` (a re-invite after a
  kick, which deletes the lapse record); each is a range read on an index declared in
  `storage/settings/collections.py` (`premium_lapse_open` partial, `relay_settings_created`,
  `relay_premium_changed`, `relay_premium_expiry`, `relay_entitlement_ends`,
  `relay_entitlement_changed`), so a run costs what changed, not the server count: a
  never-premium or long-lapsed server is not read at all. A mark that cannot be right
  (`since` missing, not a time, or later than now; `retry` not a list of ids) is ignored
  with one warning (`get_premium_sweep_mark(now)`). Without a usable mark (first run, or
  lost) it is the full scan: every not-premium state AND every guild with an entitlement
  record that no longer grants (removed or past its `ends_at`, not used up), so a lapse
  that shows only in the records (no state doc after a failed recompute) is found; it
  skips settled lapses whose state doc and records did not change after `settled_at`.
  That record scan reads every such record once, which is acceptable only because it runs
  only without a mark. The premium events and the state-change hook
  still check a server at once. The history lookup
  reads at most one entry (`guild_id` + action + `payload.ended_at >= latest_grant`,
  earliest first, projected to `payload.ended_at` / `payload.notice`), served by the
  partial index `premium_lapse_history` that `storage/settings/collections.py` declares on
  `audit_logs` (built by the engine at startup). Note `audit_logs` has a 365-day TTL, so
  after a year the entry no longer carries the end across a kick and re-invite. Each lapse episode gets exactly one
  change-history entry (`audit_logs`, `premium_lapse_grace` under `premium`, written directly
  by `_write_lapse_history` behind the `history_claim_at` claim, taken over after
  `PREMIUM_LAPSE_HISTORY_CLAIM_SECONDS`), whether or not the notice is ever delivered. It
  carries `ended_at` / `grace_ends_at` (lowered with `$min`, never raised) and the notice's
  state `payload.notice`: `due`, `sending`, `posted`, `nowhere`, `gave_up`, `not_sent`.
  After kicking and re-inviting the bot the new record takes its `ended_at` from the entry,
  so a re-stamped entitlement record moves neither the grace nor the notice.
  `commands/forward/premium_lapse.py` sweeps every 30 minutes and on the premium cog's
  `premium_expired` / `premium_revoked` / `premium_granted` events; the facade's premium
  state-change hook also runs the check at once. The notice is owed only inside the grace
  (a lapse first seen after it is `not_sent`; the panel and dashboard notes cover it), is
  claimed on the entry (`due` -> `sending`, `claim_premium_lapse_notice`) before it is
  posted, so it never goes out twice (a crash while `sending` means no post, never a second
  one), and settled by `finish_premium_lapse_notice`: no log channel, a missing or foreign
  channel, 403 or 404 = `nowhere`, never retried; a 5xx, 429, timeout or a failure before
  the send = back to `due` for a later sweep, `gave_up` after `PREMIUM_LAPSE_NOTICE_ATTEMPTS`
  (6). The dashboard's Change history says when no notice could be posted (including an
  entry still `due` or `not_sent` after the grace; `sending` after it reads "may not have
  been posted", since the bot stopped mid-send). The
  Forwarding rules list in the panel and on the dashboard marks rules beyond `run_max_rules`
  as not forwarding ("over the premium limit", or "premium expired" after the grace) and, in
  the grace, the ones beyond the free cap with the date they stop; the notes disappear once
  those rules are paused or deleted or premium returns. A server with no run-time cap gets
  no notes.
- **Premium reads fail safe and are not retried per message.** `_premium_reading` and
  `get_plan_caps` keep the last good value in-process; a failed read falls back to it, so a
  paying server is never cut off by an outage, and since the reading carries `expires_at`
  a time-limited grant still ends on time (then its grace). With no earlier reading (cold
  start, DB down) the "unknown" reading fails OPEN: premium limits, no run-time cap, nothing
  recorded or posted; plan caps fall back to `DEFAULT_BOT_SETTINGS`. After a failed read no
  new read is tried for `PREMIUM_READ_RETRY_SECONDS` (45) per guild (`_monotonic` is the
  clock, overridable in tests). The hot path adds no DB read: premium comes from
  `premium_cache` (300 s) and the settings document is the one `forward.py` already read.
- **Cooldowns are claimed, not read then stamped.** The Daily Limit Notice (`daily_warn`, 10 min)
  and the branding line (`branding`, `branding_cooldown_minutes`) go through
  `guild_manager.claim_runtime_state`: one upsert on `_id = "{guild_id}:{key}"` filtered on
  `updated_at <= now - cooldown`; a recent entry makes the upsert collide on `_id` and the
  `DuplicateKeyError` means "someone else holds it". `_id` is always unique, so this does not
  depend on the `(guild_id, key)` index. Entries written before 2026-12-04 have a random `_id`;
  while the unique index exists they make that key's claim collide until the 24h TTL removes
  them (fewer notices for at most a day after deploy, never more). Branding rolls its 20
  percent first, so a losing roll never starts the cooldown. `get_runtime_state` /
  `touch_runtime_state` remain (touch writes the same `_id`) but nothing in forward.py calls them.
- `_ensure_indexes` builds each index in its own try with its own log line, so one failure
  never skips the TTL indexes after it.
- `forward.py` re-reads `forward_rate_per_second` / `branding_cooldown_minutes` from
  `bot_settings` at most once per `_RUNTIME_CONFIG_TTL_SECONDS` (60), and applies a new rate to
  live per-guild buckets.

### Holiday favicon and avatar on the dashboard (`dashboard/holiday_brand.py`, 2026-12-17)

The pages link fixed addresses (`/favicon.png`, `/favicon.ico`, `/apple-touch-icon.png`, `/brand/bot-avatar.svg`); on a holiday `spa_fallback` in `dashboard/app.py`
answers them with the file from `assets/holidays/<holiday>/` (`favicons/` and
`avatars/bot-avatar-transparent.svg`), so nothing in the frontend changes and no rebuild is
needed. Same calendar as the bot (`utils.holiday_art.current_holiday`), no per-server switch: a favicon
is one picture for the site. Those addresses are always sent `Cache-Control: no-cache`, on a
holiday and off one, or the change would wait out a browser's cache. Off a holiday, a missing
file or a failing calendar serves the standard file as before. The other brand marks have no
holiday versions and do not switch. The calendar needs `pytz` in whichever requirements file
`docker/Dockerfile.dashboard` installs. Pinned by `test_dashboard_holiday_brand.py`.
