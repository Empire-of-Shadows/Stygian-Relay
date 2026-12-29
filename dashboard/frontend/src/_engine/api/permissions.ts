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
  /** A per-target record only (a manifest `per_target` feature, 2026-12-21): the role
   *  it is about, and that role's name (null when the role is gone or unreadable). */
  target?: string;
  target_name?: string | null;
  /** "custom" (2026-12-29) when the target is one of the bot's own things (a forwarding
   *  rule), not a role: `target` is then its id and `target_name` the bot's name for it,
   *  plain text, null when unknown. Absent on every other record. */
  target_kind?: string;
  /** This record's own grant link (a backend mounted with `record_grant_urls`,
   *  2026-12-21): only what THIS record still lacks, or null. Absent otherwise. */
  grant_url?: string | null;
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

/**
 * Send a save again for a Grant permissions watch (2026-12-21, B9). A refusal again hands
 * its NEW detail to `onRefused`, so the page shows what is still wrong instead of the
 * stale refusal, and then rejects, so the watch goes on; a new detail with no grant link
 * takes the Grant button, and so its watch, away, which stops the re-sending once nothing
 * left is fixed by a grant. Any other failure only rejects. `send` is the caller's own
 * save, so this never widens what a retry writes.
 */
export async function resendRefused<T>(
  send: () => Promise<T>,
  onRefused: (detail: PermissionDetail) => void,
): Promise<T> {
  try {
    return await send();
  } catch (error) {
    const detail = permissionDetail(error);
    if (detail) onRefused(detail);
    throw error;
  }
}

/**
 * The heading an incident is shown under: its feature label (the key when there is
 * none), and for a per-target record the target it is about (2026-12-21, "Notice per
 * role"): "Info Board (@Members)", or the id when the role's name is not known. A target
 * of the bot's own (`target_kind` "custom", 2026-12-29) is no role, so it has no "@":
 * "Message Forwarding (Announcements)".
 */
export function incidentLabel(incident: PermissionIncident): string {
  const base = typeof incident.label === "string" && incident.label ? incident.label : incident.feature;
  const name = typeof incident.target_name === "string" ? incident.target_name.trim() : "";
  if (name) return base + (incident.target_kind === "custom" ? " (" : " (@") + name + ")";
  const target = typeof incident.target === "string" ? incident.target.trim() : "";
  return target ? base + " (" + target + ")" : base;
}

function permissionsOf(url: string): bigint | null {
  const match = /[?&]permissions=(\d+)(?:&|$)/.exec(url);
  return match ? BigInt(match[1]) : null;
}

/**
 * One grant link asking for everything `urls` ask for together (the bitwise OR of their
 * `permissions`), built on the first usable one; null when none is a Discord authorize
 * link with a permissions value. Each per-record link asks for the bot's role plus what
 * that record lacks, so the OR is the role plus what any of them lacks.
 */
export function combinedGrantUrl(urls: ReadonlyArray<string | null | undefined>): string | null {
  let first: string | null = null;
  let bits = BigInt(0);
  for (const url of urls) {
    const link = asGrantUrl(url);
    if (!link) continue;
    const value = permissionsOf(link);
    if (value === null) continue;
    if (first === null) first = link;
    bits = bits | value;
  }
  if (first === null) return null;
  return first.replace(/([?&]permissions=)\d+/, "$1" + bits.toString());
}

/**
 * Only the incidents of `features` (all of them, unchanged, when omitted). The grant
 * link of the filtered list asks only for what those incidents lack when every record
 * carries its own link (`record_grant_urls`); otherwise it is the whole server's link,
 * kept only while one of them can be fixed by a grant (the older rule).
 */
export function incidentsFor(
  response: PermissionIncidentsResponse | null | undefined,
  features?: readonly string[],
): PermissionIncidentsResponse | null {
  if (!response || !Array.isArray(response.incidents)) return null;
  if (!features) return response;
  const incidents = response.incidents.filter((i) => isRecord(i) && features.includes(i.feature));
  const ownLinks = incidents.length > 0 && incidents.every((i) => "grant_url" in i);
  const grant_url = ownLinks
    ? combinedGrantUrl(incidents.map((i) => (i.fixable_by_grant ? i.grant_url : null)))
    : incidents.some((i) => i.fixable_by_grant) ? response.grant_url : null;
  return { incidents, grant_url };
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
      label: incidentLabel(incident),
    });
  }
  if (problems.length === 0) return null;
  return { message: INCIDENTS_MESSAGE, problems, warnings: [], grant_url: asGrantUrl(response.grant_url) };
}

// -- Round E1 (2026-12-22): readiness before the press, locked settings -------------------

/** One switch's readiness (`GET /api/guilds/{id}/switch-readiness`, engine
 *  `add_switch_readiness_route`): whether the bot could honour it if it were switched on
 *  now, and if not what it lacks, in the panel's words. */
export interface SwitchReadinessEntry {
  ready: boolean;
  problems: PermissionProblemItem[];
  /** Discord's authorize page granting what a grant fixes, or null. */
  grant_url: string | null;
  /** Round E3 (2026-12-22): false when the check could not run (an entry then reads
   *  ready, and `problems` say what could not be checked). True when absent. */
  checked: boolean;
  /** Round E3: the SAVED settings that keep the switch from being ready, each with its
   *  way out ("switch_off" or "clear"), which a lock never refuses. */
  causes: ReadyCause[];
}

/** A saved setting that keeps a switch from being ready (engine `switch_ready_causes`). */
export interface ReadyCause {
  setting: string;
  label: string;
  action: "switch_off" | "clear";
  /** The plain sentence for the admin. */
  text: string;
}

/** The readiness answer: every switch path of the bot's manifest. */
export interface SwitchReadinessResponse {
  switches: Record<string, SwitchReadinessEntry>;
}

/** The heading over a switch that cannot be switched on yet. */
export const NOT_READY_MESSAGE = "This cannot be switched on yet.";

/** The heading over a switch whose check could not run (round E3): it is not greyed out,
 *  and the save checks it again. */
export const NOT_CHECKED_MESSAGE =
  "The bot could not check this switch just now. Saving it checks again.";

/** A way out of a locked section (round E3, "no dead ends"): what the button says. */
export function reductionLabel(label: string, action: "switch_off" | "clear"): string {
  return action === "switch_off" ? `Switch ${label} off` : `Clear ${label}`;
}

/** The one line over a feature's settings while the feature is off (the core's
 *  `manifest.LOCKED_TEXT`, with the label plain). */
export const LOCKED_TEXT = "Switch {label} on first to change its settings.";

/** `LOCKED_TEXT` for one feature. */
export function lockedText(label: string): string {
  return LOCKED_TEXT.replace("{label}", label);
}

/**
 * A readiness answer read defensively: entries that are not records, or whose `ready` is
 * not a boolean, are dropped; a grant link that is not Discord's authorize page is dropped.
 * Null when the value is not an answer at all.
 */
export function asSwitchReadiness(value: unknown): SwitchReadinessResponse | null {
  if (!isRecord(value) || !isRecord(value.switches)) return null;
  const switches: Record<string, SwitchReadinessEntry> = {};
  for (const [path, raw] of Object.entries(value.switches)) {
    if (!isRecord(raw) || typeof raw.ready !== "boolean") continue;
    switches[path] = {
      ready: raw.ready,
      problems: asItems(raw.problems),
      grant_url: asGrantUrl(raw.grant_url),
      checked: raw.checked !== false,
      causes: asCauses(raw.causes),
    };
  }
  return { switches };
}

function asCauses(value: unknown): ReadyCause[] {
  if (!Array.isArray(value)) return [];
  const out: ReadyCause[] = [];
  for (const raw of value) {
    if (!isRecord(raw)) continue;
    const action = raw.action === "switch_off" || raw.action === "clear" ? raw.action : null;
    if (action === null || typeof raw.text !== "string" || typeof raw.setting !== "string") continue;
    out.push({ setting: raw.setting, label: typeof raw.label === "string" ? raw.label : raw.setting,
               action, text: raw.text });
  }
  return out;
}

/** True when `path` is known and ready, or not in the answer at all (nothing to hold back).
 *  An entry whose check could not run (`checked: false`) reads ready (round E3). */
export function switchReady(readiness: SwitchReadinessResponse | null | undefined, path: string): boolean {
  const entry = readiness?.switches?.[path];
  return !entry || entry.ready || entry.checked === false || entry.problems.length === 0;
}

/**
 * Why the switch at `path` must stay greyed out, as a detail `PermissionProblem` shows, or
 * null. Never for a switch that is ON (`isOn`): the admin must always be able to switch it
 * off. Null too when the answer is missing or the switch is ready. Since round E3 the
 * saved settings that cause it follow the problems, one line each, naming the setting
 * and its way out.
 */
export function switchBlocked(
  readiness: SwitchReadinessResponse | null | undefined,
  path: string,
  isOn: boolean,
): PermissionDetail | null {
  if (isOn || switchReady(readiness, path)) return null;
  const entry = readiness!.switches[path];
  const causes: PermissionProblemItem[] = (entry.causes ?? []).map((cause) => ({
    text: cause.text, missing: [], fixable_by_grant: false, setting: cause.setting,
  }));
  return { message: NOT_READY_MESSAGE, problems: [...entry.problems, ...causes], warnings: [],
           grant_url: entry.grant_url };
}

/**
 * Round E3 (2026-12-22): the note for a switch whose check could not run, or null. The
 * switch is not greyed out (a page never holds a switch back because the check could not
 * run); the note says so, as a warning, with nothing to grant. Null for a switch that is
 * ON, for one that was checked, and when there is no answer.
 */
export function switchUnchecked(
  readiness: SwitchReadinessResponse | null | undefined,
  path: string,
  isOn: boolean,
): PermissionDetail | null {
  const entry = readiness?.switches?.[path];
  if (isOn || !entry || entry.checked !== false) return null;
  return { message: NOT_CHECKED_MESSAGE, problems: [], warnings: entry.problems, grant_url: null };
}
