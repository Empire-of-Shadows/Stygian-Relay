/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
/**
 * The permission shapes a dashboard backend sends (engine `backend/permissions.py`,
 * added 2026-12-20, opt-in), and the readers that pull them out of a failed request.
 *
 * Pure: no runtime imports, so it runs anywhere (the engine's node checks load it as is).
 * The network calls that go with it live in `permissionRoutes.ts`.
 */

/** One thing the bot cannot do (a problem) or will do less well (a warning). */
export interface PermissionProblemItem {
  /** What the admin reads. May hold `**bold**` and `<#channel id>`; never HTML. */
  text: string;
  /** The permission names it is about (discord.py names, for example `manage_roles`). */
  missing: string[];
  /** True when the bot lacks one of them server-wide, so the Grant button fixes it. */
  fixable_by_grant: boolean;
  /** The stored setting (dotted path) it came from, when there is one. */
  setting: string | null;
  /** A heading shown above the text (an incident's feature label). */
  label?: string;
}

/** The 422 `detail` of a refused save, and the body of a warnings answer. */
export interface PermissionDetail {
  message: string;
  problems: PermissionProblemItem[];
  warnings: PermissionProblemItem[];
  /** Discord's authorize page granting the missing server permissions, or null. */
  grant_url: string | null;
}

/** One open runtime failure, from `GET /api/guilds/{id}/permission-incidents`. */
export interface PermissionIncident {
  feature: string;
  label: string;
  text: string;
  missing: string[];
  last_seen: number | null;
  count: number;
  fixable_by_grant: boolean;
}

export interface PermissionIncidentsResponse {
  incidents: PermissionIncident[];
  grant_url: string | null;
}

/** The sentence above the Grant permissions button (the admin panel's GRANT_LINK_SENTENCE). */
export const GRANT_LINK_SENTENCE =
  "Someone with Manage Server can grant the missing server permissions with the button below.";

/** The heading of the open-incidents notice. */
export const INCIDENTS_MESSAGE = "Needs attention: the bot was refused something it tried to do.";

/** Only Discord's own authorize page is ever offered as a grant link. */
export const GRANT_URL_PREFIX = "https://discord.com/oauth2/authorize?";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asNames(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((n): n is string => typeof n === "string") : [];
}

function asItem(value: unknown): PermissionProblemItem | null {
  if (!isRecord(value) || typeof value.text !== "string") return null;
  const item: PermissionProblemItem = {
    text: value.text,
    missing: asNames(value.missing),
    fixable_by_grant: value.fixable_by_grant === true,
    setting: typeof value.setting === "string" ? value.setting : null,
  };
  if (typeof value.label === "string" && value.label) item.label = value.label;
  return item;
}

function asItems(value: unknown): PermissionProblemItem[] {
  if (!Array.isArray(value)) return [];
  return value.map(asItem).filter((i): i is PermissionProblemItem => i !== null);
}

function asGrantUrl(value: unknown): string | null {
  return typeof value === "string" && value.startsWith(GRANT_URL_PREFIX) ? value : null;
}

/**
 * The permission detail in a value, or null when it is not one. Accepts the `detail`
 * object itself (`{message, problems, warnings, grant_url}`); anything malformed inside it
 * is dropped, and a grant link that is not Discord's authorize page is dropped too.
 */
export function asPermissionDetail(value: unknown): PermissionDetail | null {
  if (!isRecord(value) || !Array.isArray(value.problems)) return null;
  const problems = asItems(value.problems);
  const warnings = asItems(value.warnings);
  if (problems.length === 0 && warnings.length === 0) return null;
  return {
    message: typeof value.message === "string" ? value.message : "",
    problems,
    warnings,
    grant_url: asGrantUrl(value.grant_url),
  };
}

/**
 * The permission detail a failed request carried, or null.
 *
 * Reads the `body` an `ApiError` keeps (`{detail: {...}}`), so a page can do:
 *
 *     try { await api.saveSettings(...) }
 *     catch (e) { setProblem(permissionDetail(e)); setError(formatError(e)); }
 *
 * A string or list `detail` (every other refusal) gives null.
 */
export function permissionDetail(error: unknown): PermissionDetail | null {
  if (typeof error !== "object" || error === null) return null;
  const body = (error as { body?: unknown }).body;
  if (!isRecord(body)) return null;
  return asPermissionDetail(body.detail);
}

/** The open incidents as a detail `PermissionProblem` can show (null when there are none). */
export function incidentsDetail(response: PermissionIncidentsResponse | null | undefined): PermissionDetail | null {
  if (!response || !Array.isArray(response.incidents) || response.incidents.length === 0) return null;
  const problems: PermissionProblemItem[] = [];
  for (const incident of response.incidents) {
    if (!isRecord(incident) || typeof incident.text !== "string") continue;
    problems.push({
      text: incident.text,
      missing: asNames(incident.missing),
      fixable_by_grant: incident.fixable_by_grant === true,
      setting: null,
      label: typeof incident.label === "string" && incident.label ? incident.label : incident.feature,
    });
  }
  if (problems.length === 0) return null;
  return { message: INCIDENTS_MESSAGE, problems, warnings: [], grant_url: asGrantUrl(response.grant_url) };
}
