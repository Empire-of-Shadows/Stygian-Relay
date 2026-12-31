import type {
  AuditLogResponse,
  Channel,
  ConfigPatch,
  DeleteUserDataResponse,
  Guild,
  GuildConfig,
  GuildOverview,
  Me,
  PlanLimits,
  PremiumStatus,
  PrivacyChanges,
  PrivacyChoices,
  RelayViewResponse,
  Role,
  Rule,
  RulesResponse,
  RuleWriteBody,
  ScopeGuild,
  StaffMe,
  StaffServerList,
  StaffSummary,
  StaffUsage,
  StatsResponse,
  UsageWindowDays,
} from "./types";
import { apiFetch, discordLoginUrl } from "../_engine/api/http";
import type { PermissionDetail } from "../_engine/api/permissions";
import type { CreateAbilities } from "../_engine/components/settings/create";

// Re-export the shared transport surface so pages keep importing from "./api/client".
export {
  UnauthorizedError,
  ApiError,
  TimeoutError,
  discordLoginUrl,
  logout,
} from "../_engine/api/http";

/**
 * The Discord sign-in link, returning to `path` afterwards.
 *
 * The server only honours a full URL on an allowed host, so a bare "/settings/..." path
 * was dropped and every sign-in landed on /me. This turns a same-site path into an
 * absolute URL on this origin. Anything else (another site, a protocol-relative "//" or
 * /login itself) gets the plain sign-in link, so the parameter cannot become an open
 * redirect.
 */
export function signInUrl(path: string | null | undefined): string {
  if (!path || !path.startsWith("/") || path.startsWith("//") || path.startsWith("/\\")) {
    return discordLoginUrl();
  }
  try {
    const url = new URL(path, window.location.origin);
    if (url.origin !== window.location.origin || url.pathname === "/login") {
      return discordLoginUrl();
    }
    return discordLoginUrl(url.href);
  } catch {
    return discordLoginUrl();
  }
}

export const api = {
  me: () => apiFetch<Me>("/api/me", { suppressAuthHandler: true }),
  guilds: () => apiFetch<Guild[]>("/api/guilds"),
  botInviteUrl: () => apiFetch<{ url: string | null }>("/api/bot-invite-url"),
  channels: (gid: string) => apiFetch<Channel[]>(`/api/guilds/${gid}/channels`),
  roles: (gid: string) => apiFetch<Role[]>(`/api/guilds/${gid}/roles`),
  createAbilities: (gid: string) =>
    apiFetch<CreateAbilities>(`/api/guilds/${gid}/create-abilities`),
  createRole: (gid: string, name: string) =>
    apiFetch<Role>(`/api/guilds/${gid}/roles`, { method: "POST", body: JSON.stringify({ name }) }),
  createChannel: (gid: string, name: string, kind: string, parentId: string | null) =>
    apiFetch<Channel>(`/api/guilds/${gid}/channels`, {
      method: "POST",
      body: JSON.stringify({ name, kind, parent_id: parentId }),
    }),

  overview: (gid: string) => apiFetch<GuildOverview>(`/api/guilds/${gid}/overview`),

  rules: (gid: string) => apiFetch<RulesResponse>(`/api/guilds/${gid}/rules`),
  // The write body is its own type rather than a mangled `Omit<Rule, ...>`: a Rule holds
  // channel ids as numbers and its settings sections nested under `settings`, while the
  // API takes ids as strings and each settings section as a top-level field.
  createRule: (gid: string, body: RuleWriteBody) =>
    apiFetch<Rule>(`/api/guilds/${gid}/rules`, { method: "POST", body: JSON.stringify(body) }),
  getRule: (gid: string, rid: string) => apiFetch<Rule>(`/api/guilds/${gid}/rules/${rid}`),
  updateRule: (gid: string, rid: string, body: RuleWriteBody) =>
    apiFetch<{ ok: boolean; permission_warnings?: PermissionDetail | null }>(
      `/api/guilds/${gid}/rules/${rid}`, { method: "PUT", body: JSON.stringify(body) },
    ),
  deleteRule: (gid: string, rid: string) =>
    apiFetch<void>(`/api/guilds/${gid}/rules/${rid}`, { method: "DELETE" }),
  toggleRule: (gid: string, rid: string) =>
    apiFetch<{ is_active: boolean; permission_warnings: PermissionDetail | null }>(
      `/api/guilds/${gid}/rules/${rid}/toggle`, { method: "PATCH", body: "{}" },
    ),
  // What a rule still lacks right now: the Grant permissions button asks again.
  rulePermissions: (gid: string, rid: string) =>
    apiFetch<{ permission_warnings: PermissionDetail | null }>(`/api/guilds/${gid}/rules/${rid}/permissions`),

  stats: (gid: string, days = 30) =>
    apiFetch<StatsResponse>(`/api/guilds/${gid}/stats?days=${days}`),

  premium: (gid: string) => apiFetch<PremiumStatus>(`/api/guilds/${gid}/premium`),
  // Public: the login page shows the limits before anybody has signed in.
  planLimits: () => apiFetch<PlanLimits>("/api/plan-limits", { suppressAuthHandler: true }),

  config: (gid: string) => apiFetch<GuildConfig>(`/api/guilds/${gid}/config`),
  saveConfig: (gid: string, patch: ConfigPatch) =>
    apiFetch<{ ok: boolean }>(`/api/guilds/${gid}/config`, { method: "PUT", body: JSON.stringify(patch) }),

  auditLog: (gid: string, before?: string | null, category?: string | null, limit = 50) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (before) params.set("before", before);
    if (category) params.set("category", category);
    return apiFetch<AuditLogResponse>(`/api/guilds/${gid}/audit-log?${params.toString()}`);
  },

  // ── The member's own data. Signed-in only; no panel access needed. ──────

  getUserPrivacy: () => apiFetch<PrivacyChoices>("/api/user/privacy"),
  // Sends only the choices that changed; answers with everything as stored after.
  saveUserPrivacy: (changes: PrivacyChanges) =>
    apiFetch<PrivacyChoices>("/api/user/privacy", {
      method: "PUT",
      body: JSON.stringify(changes),
    }),

  userDataGuilds: () => apiFetch<ScopeGuild[]>("/api/user/data/guilds"),

  /**
   * A plain URL rather than a fetch: the response is a file attachment, and letting the
   * browser follow the link is what gets it a Save dialog. The session cookie rides along
   * because it is a same-origin navigation.
   */
  exportUserDataUrl: (gid: string | null) =>
    gid ? `/api/user/data/export?guild_id=${encodeURIComponent(gid)}` : "/api/user/data/export",

  deleteUserData: (gid: string | null) =>
    apiFetch<DeleteUserDataResponse>("/api/user/data", {
      method: "DELETE",
      body: JSON.stringify({ confirm: true, guild_id: gid }),
    }),

  relayView: (gid?: string | null) =>
    apiFetch<RelayViewResponse>(
      gid ? `/api/user/relay-view?guild=${encodeURIComponent(gid)}` : "/api/user/relay-view",
    ),

  /* The staff dashboard. The summary answers any Relay staff member; the
   * server list and usage answer only `relay.stats`. All three are 404 for
   * everyone else. */
  staffSummary: () => apiFetch<StaffSummary>("/api/staff/summary"),
  staffServers: () => apiFetch<StaffServerList>("/api/staff/servers"),
  /** Omit the server to count across every server. */
  staffUsage: (days: UsageWindowDays, guildId?: string | null, feature?: string | null) => {
    const params = new URLSearchParams();
    params.set("days", String(days));
    if (guildId) params.set("guild_id", guildId);
    if (feature) params.set("feature", feature);
    return apiFetch<StaffUsage>(`/api/staff/usage?${params.toString()}`);
  },
};

/** The staff permission that opens server-level figures: the server list and usage. */
export const STAFF_STATS_PERMISSION = "relay.stats";

/** True when any of `permissions` is one of Stygian-Relay's (the Staff page opens). */
export function isRelayStaff(permissions: string[]): boolean {
  return permissions.some((p) => p.startsWith("relay."));
}

let staffPermissionsRequest: Promise<string[]> | null = null;

/**
 * The signed-in user's staff permissions, asked for once per page load and
 * shared by every caller (the header asks on every page). Anyone who is not
 * staff, and any failure, reads as no permissions: the link stays hidden, and
 * the server refuses the staff routes regardless of what this says.
 *
 * suppressAuthHandler: a 401 here means "not signed in", which the page itself
 * handles; it must not bounce the visitor to /login.
 */
export function staffPermissions(): Promise<string[]> {
  if (!staffPermissionsRequest) {
    staffPermissionsRequest = apiFetch<StaffMe>("/api/staff/me", { suppressAuthHandler: true })
      .then((r) => (Array.isArray(r.permissions) ? r.permissions : []))
      .catch(() => {
        // Not cached on failure, so a later page can ask again.
        staffPermissionsRequest = null;
        return [];
      });
  }
  return staffPermissionsRequest;
}
