/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
/**
 * The change history as a dashboard names it (round J3, 2026-12-25).
 *
 * The bot's audit route names every entry with `dashboard_engine/backend/history.py`: the
 * settings feature it belongs to and the setting's own label, both from the ONE layout the
 * Discord admin panel and the settings page read (owner ruling 2026-12-23), whichever side
 * made the change. What the layout does not know comes back as null, and the page then shows
 * the stored section or key: `historySection` and the entry's own `key`.
 *
 * Opt-in: a dashboard that imports none of this is unchanged.
 */

/** A settings feature (or another named section) an admin can filter the history by. */
export interface HistoryFeature {
  key: string;
  label: string;
}

/** How many changes one feature has; `label` is the stored section for one nobody knows. */
export interface HistoryCount extends HistoryFeature {
  count: number;
}

/** What one entry is called. */
export interface HistoryName {
  /** The layout's feature key, or null when the layout does not know the entry. */
  feature: string | null;
  feature_label: string | null;
  /** The setting's label, or null when only its feature is known. */
  setting_label: string | null;
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function asText(v: unknown): string | null {
  return typeof v === "string" && v ? v : null;
}

/** One entry's names; anything missing or malformed is null, so the page shows what is stored. */
export function asHistoryName(raw: unknown): HistoryName {
  const v = isObject(raw) ? raw : {};
  return {
    feature: asText(v.feature),
    feature_label: asText(v.feature_label),
    setting_label: asText(v.setting_label),
  };
}

/** The filter's list, in order; malformed rows are dropped, anything else answers []. */
export function asHistoryFeatures(raw: unknown): HistoryFeature[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((v) => {
    const key = isObject(v) ? asText(v.key) : null;
    return key && isObject(v) ? [{ key, label: asText(v.label) ?? key }] : [];
  });
}

/** The changes per feature; a row without a real count is dropped. */
export function asHistoryCounts(raw: unknown): HistoryCount[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((v) => {
    const [feature] = asHistoryFeatures([v]);
    const count = isObject(v) ? v.count : null;
    return feature && typeof count === "number" && Number.isFinite(count) ? [{ ...feature, count }] : [];
  });
}

/** The section to show for an entry: its feature's label, else the section as stored. */
export function historySection(entry: HistoryName & { section: string }): string {
  return entry.feature_label ?? entry.section;
}
