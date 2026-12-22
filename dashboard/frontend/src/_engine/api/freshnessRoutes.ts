/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { apiFetch } from "./http";

/**
 * The server-list calls an invite or a server switch waits on (2026-12-22, promoted from
 * TheCodex's and TheHost's own `api/client.ts`, owner ruling "no drift"). A bot's
 * `client.ts` hands them on (`api.refreshSessionGuilds`, `api.guildsPreferring`), so its
 * pages are unchanged. The grant watch's forget-cache call lives in `permissionRoutes.ts`.
 */

/**
 * Read the member's own server list from Discord again, so a server just created or
 * joined shows (`POST /api/session/refresh-guilds`, the engine's `make_freshness_router`;
 * at most once per 15 s per session on the server side). An invite link's `forget`.
 */
export function refreshSessionGuilds(): Promise<{ refreshed: boolean }> {
  return apiFetch<{ refreshed: boolean }>("/api/session/refresh-guilds", { method: "POST" });
}

/**
 * The bot's `GET /api/guilds` list while an invite watch waits on one server: the bot's
 * route asks Discord about that server first (`?prefer=`, the engine's
 * `discord_cache.bot_guild_ids_with(..., prefer=)`). `G` is the bot's own guild type.
 * Only for a bot whose `GET /guilds` reads `prefer` (codex and host).
 */
export function fetchGuildsPreferring<G>(guildId: string): Promise<G[]> {
  return apiFetch<G[]>(`/api/guilds?prefer=${encodeURIComponent(guildId)}`);
}
