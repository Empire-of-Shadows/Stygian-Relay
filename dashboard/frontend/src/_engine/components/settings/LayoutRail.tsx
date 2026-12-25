/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { Fragment, type ReactNode } from "react";
import {
  MAIN_GROUP,
  layoutLabels,
  layoutSearchText,
  type LayoutFeature,
  type SettingsLayout,
} from "../../api/layout";

/*
 * The settings rail drawn from the bot's settings layout (round G1b, 2026-12-23, owner
 * rulings: the panel and the dashboard list the same features in the same order with the
 * panel's names, declared once). Entries come in the layout's order under its dividers'
 * headings ("Feature Configurations", "Danger Zone"); the entries above the first divider
 * have no heading, as on the panel's front screen.
 *
 * The search box stays the page's: `query` filters entries by every label the layout gives
 * them (the feature's, its items' and their parts') plus the bot's own `searchText` per
 * entry (help texts). With `searchDescriptions` (round J1, 2026-12-24) the search also reads
 * every description and dashboard extra the layout gives the entry (`layoutSearchText`), so
 * the bot keeps only the words that are no description in `searchText`. `after` puts the bot's own links (a change history) after a group's
 * entries, by the group's key ("main" for the entries above the first divider); pass null
 * for one that does not match the search.
 */

export type RailBadgeTone = "ok" | "warn" | "";

export interface RailBadge {
  text: string;
  tone: RailBadgeTone;
}

export interface LayoutRailProps {
  layout: SettingsLayout;
  /** The key of the entry shown. */
  active: string;
  onSelect: (key: string) => void;
  /** An entry's badge, or null for none. */
  badge?: (key: string) => RailBadge | null;
  query?: string;
  /** The bot's own search words per entry key, beside the layout's labels. */
  searchText?: Record<string, readonly string[]>;
  /** Round J1: search the layout's descriptions and extras too, not only its labels. */
  searchDescriptions?: boolean;
  /** The bot's own rail links after a group's entries, by group key. */
  after?: Record<string, ReactNode | null | undefined>;
  ariaLabel?: string;
}

/** Whether an entry matches a search (an empty one matches everything). */
export function featureMatches(
  feature: LayoutFeature,
  query: string,
  extra: readonly string[] = [],
  descriptions = false,
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const own = descriptions ? layoutSearchText(feature) : layoutLabels(feature);
  return [...own, ...extra].some((s) => s.toLowerCase().includes(q));
}

export function LayoutRail({
  layout,
  active,
  onSelect,
  badge,
  query = "",
  searchText = {},
  searchDescriptions = false,
  after = {},
  ariaLabel = "Settings sections",
}: LayoutRailProps) {
  // Groups in order: the entries above the first divider, then one per divider.
  const groups: { key: string; label: string | null; features: LayoutFeature[] }[] = [
    { key: MAIN_GROUP, label: null, features: [] },
  ];
  for (const entry of layout.entries) {
    if (entry.type === "divider") {
      groups.push({ key: entry.key, label: entry.label, features: [] });
    } else {
      groups[groups.length - 1].features.push(entry);
    }
  }

  let shown = 0;
  const drawn = groups.map((group) => {
    const features = group.features.filter((f) => featureMatches(f, query, searchText[f.key], searchDescriptions));
    const extra = after[group.key] ?? null;
    if (features.length === 0 && extra === null) return null;
    shown += features.length + (extra === null ? 0 : 1);
    return (
      <Fragment key={group.key}>
        {group.label !== null && <div className="set-rail__grp">{group.label}</div>}
        {features.map((feature) => {
          const b = badge ? badge(feature.key) : null;
          const isActive = feature.key === active;
          return (
            <button
              key={feature.key}
              type="button"
              className={"set-rail__item" + (isActive ? " is-active" : "")}
              aria-current={isActive ? "page" : undefined}
              data-layout-key={feature.key}
              onClick={() => onSelect(feature.key)}
            >
              <span>{feature.label}</span>
              {b && (
                <span className={"set-rail__badge" + (b.tone ? ` set-rail__badge--${b.tone}` : "")}>
                  {b.text}
                </span>
              )}
            </button>
          );
        })}
        {extra}
      </Fragment>
    );
  });

  return (
    <nav className="set-rail" aria-label={ariaLabel}>
      {drawn}
      {shown === 0 && <p className="set-rail__empty">Nothing here matches "{query.trim()}".</p>}
    </nav>
  );
}
