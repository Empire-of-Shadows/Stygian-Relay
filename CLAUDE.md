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
| `admin/` | **Vendored `admin_engine`** (the shared `/admin panel`), at the repo root. `admin/settings/` is the bot-owned seam: `bindings.py`, `panel_configs.py`, and `forwarding_actions.py` (the Add-Rule wizard and the Forwarding Rules list with its Delete action; the section opens straight into the list). The Manager Role leaf is gated on Manage Server (`manage_guild_pre_check`, corrected 2026-09-13), and the seam handlers write no audit entries of their own - the engine audits every panel write; `bindings.audit_log_entry` files the Forwarding Rules section under category `rules`. Branding text + tier resolution are inlined in `bindings.py` (valid variant - the engine reads them through the bindings seam, so there is no separate `panel_branding.py` / `role_auth.py`). The panel is **ADMIN-ONLY**: `bindings.resolve_panel_role` returns exactly `"admin"` or `"none"` (Administrator / Manage Server, or the configured `manager_role_id`). There is no Mod tier, no `MOD_ALLOWED_CATEGORIES` binding, and no `PanelNode.mod_allowed` flags in relay's tree; `manager_role_id` is a **full delegation** of admin access (relay's equivalent of the fleet's Panel Access Roles), never a limited tier. (The engine's mod machinery was stripped from the masters fleet-wide on 2026-08-06 - `PanelNode.mod_allowed` and `MOD_ALLOWED_CATEGORIES` no longer exist anywhere, so do not go looking for them.) `admin/admin_cog.py` is the only `def setup(...)` under `admin/`, so discovery picks up exactly it. |
| `storage/` | **Vendored `storage_engine`**. `storage/settings/` is the bot-owned seam: `bindings.py`, `collections.py` (the collection registry plus the concrete `DatabaseManager` and the shared `db_manager`), and `user_preferences.py` (members' privacy choices, read on the forwarding path). (Corrected 2026-09-13: this row named `define_collections.py` and `manager.py`, which no longer exist.) The bespoke `database/` package it replaced is gone; `database_properties.py` is gone too - the engine base builds the per-collection accessor map (`db_manager.<key>`) itself. |
| `storage/bot_specific/relay/` | Relay's domain layer - **master-owned**, authored in `../../EmpireSystems/storage_engine/bot_specific/relay/` and vendored here. Grouped by feature: `guild/` (`guild_manager.py`, `constants.py`, `permissions.py`), `forwarding/` (`rule_schema.py`), `audit/` (`writer.py`), plus flat `exceptions.py` / `utils.py` (plumbing, deliberately not directories). Reaches Mongo through the engine's pymongo connection. Import the singletons from the facade: `from storage.bot_specific.relay import db_manager, guild_manager, audit_log, premium_manager`. Entitlement-backed premium was **promoted out of here into the shared engine** (`storage.premium` - bot-agnostic `PremiumManager` + `PremiumState`, DB name injected); this package's `__init__.py` still wires the relay-specific singleton (`db_name="discord_forwarding_bot"`, opt-in `premium_subscriptions` legacy migration, and the premium-cache-invalidation hook into `GuildManager`). |
| `logger/` | Bot-owned email `ErrorReporter` add-on (`error_reporter.py`, `email_templates.py`, `reporting_types.py`) - the survivor of the old logging package; wired onto the root logger in `Relay.py` (ERROR+ → email). Structured logging comes from the vendored loguru `storage.log`; `Relay.py` calls `setup_application_logging` (loguru sinks + stdlib→loguru intercept on root) and then hangs the email `ReportingHandler` off root, so an ERROR renders once via loguru and is queued for email. (Email transport is moving to Proton.) |
| `status/` | Presence / idle rotation. |
| `dashboard/` | FastAPI backend (`routers/`, `services/`, `auth/`) + React/Vite SPA (`frontend/`). Standalone: it does **not** import the bot's `storage/` package. Access is **admin-only** and mirrors the bot: `dashboard/auth/panel_role.py` resolves exactly `"admin"` or `"none"` from live MANAGE_GUILD or the delegated `manager_role_id`, and `require_panel_access` 403s anything else. |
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
  channel: text + announcement too since 2026-12-04, because only the bot posts there). Changed roles (manager role, author-filter roles) must be in this server, but
  that lookup fails OPEN. A cross-server destination is by design and is authorized by the
  destination server's `inbound_allowed_guilds` (dashboard at save time, `forward.py` on every
  message against the channel's real server); the bot's global `bot.get_channel` for rule
  destinations is deliberate for that reason. Whether the destination channel is in that
  server ALSO fails closed (owner ruling 2026-11-21): an unreadable listing of that server is a
  503 "try again". The Manager Role refuses @everyone (always, no lookup needed) and
  integration-managed roles (fails open), on the dashboard and in the panel; the panel side is
  the engine's `value_validator` hook on the node, calling the vendored
  `check_delegation_role`. The inbound allowlist is capped at the panel text
  box (`INBOUND_TEXT_MAX`, 2000 characters joined) so the panel screen always opens.
- **No role is handed out to members.** The only role the bot assigns is the premium role,
  synced to the guild OWNER only (`commands/premium/cog.py::_sync_roles`), which the owner ruled
  out of the fleet's dangerous-role rule (2026-11-21). The Manager Role is a gating role. So the
  engine's dangerous-permission refusal (`admin/permission_checks.py`) has no relay node to apply
  to; a future role the bot hands out must set `requires_role_manage=True` and check again at
  the moment of giving.

## Forwarding switch, audit categories, migrations (2026-09-13)

- `features.forwarding_enabled` is the one master switch: the forwarder, the panel and the
  dashboard all read and write it, and a missing key means ON everywhere. The old top-level
  `is_enabled` field is no longer read or written by anything (older documents may still
  carry it).
- Audit categories: `rules` for anything about a rule (wizard create, panel delete, bot
  auto-pause, dashboard edits), `settings` for server settings, `premium` for grants. The
  dashboard's Change history filters on these.
- Relay's migrations live in `../../TestsAndMigrations/Stygian-Relay/migrations/scripts/`
  (dry run by default, `--apply`, `--rollback <backup>`; run from that folder with
  `python -m migrations.scripts.<name>`).

