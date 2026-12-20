/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { apiFetch } from "./http";
import type { PermissionIncidentsResponse } from "./permissions";

/**
 * The engine routes the permission notices call (added 2026-12-20, opt-in). Each bot
 * mounts them under `/api`: `make_freshness_router` (forget-cache) and
 * `make_permission_router` (permission-incidents) in its `app.py`.
 */

/**
 * Drop the server's cached roles, channels and the bot's member record, so a permission
 * just granted reads as held (`POST /api/guilds/{id}/forget-cache`, at most once per
 * server per 10 s on the server side).
 */
export function forgetGuildCache(guildId: string): Promise<{ forgotten: boolean }> {
  return apiFetch<{ forgotten: boolean }>(
    `/api/guilds/${encodeURIComponent(guildId)}/forget-cache`,
    { method: "POST" },
  );
}

/** The server's open runtime permission failures (`GET /api/guilds/{id}/permission-incidents`). */
export function fetchPermissionIncidents(guildId: string): Promise<PermissionIncidentsResponse> {
  return apiFetch<PermissionIncidentsResponse>(
    `/api/guilds/${encodeURIComponent(guildId)}/permission-incidents`,
  );
}
