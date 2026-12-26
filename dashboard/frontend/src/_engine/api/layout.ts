/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
/**
 * A bot's settings layout, as its dashboard draws it (round G1b, 2026-12-23).
 *
 * The bot's backend sends `dashboard_engine/backend/layout.py` `layout_payload(...)`: the
 * ONE declaration of the order and the names its Discord admin panel and this dashboard
 * share (owner rulings 2026-12-23), filtered to what the dashboard draws, with the settings
 * locks every stored value sits under. `LayoutRail` and `LayoutForm` draw it; the bot
 * supplies only the fields themselves (renderers keyed by item key).
 *
 * Descriptions (round J1, 2026-12-24, owner ruling 2026-12-23: the panel and the dashboard
 * show the same descriptions): every node carries `description` (the shared text, what the
 * thing is or does) and `extra` (only how to operate it on the dashboard), both "" when the
 * layout declares none. Both are the small Discord markdown the panel draws; draw them with
 * `components/settings/LayoutText.tsx`, never as HTML.
 *
 * Options (round J2, 2026-12-25: the panel and the dashboard offer the same choices in the
 * same words): a setting picked from a fixed list carries `options`, [] when the layout
 * declares none. Hand them to `OptionSelect` / `MultiOptionField` through `textOptions` /
 * `numberOptions`, and name a stored value elsewhere with `optionText`.
 *
 * Readouts (round J6b, 2026-12-25: the panel and the dashboard name the numbers and facts a
 * status screen shows in the same words): an entry carries `readouts`, {} when the layout
 * declares none. They are not settings; read one with `readoutLabel`.
 *
 * Opt-in: a dashboard that imports none of this is unchanged.
 */

/** One stored value: its dotted config path, its label, and the master switch paths whose
 *  lock covers it, outermost first (drawn only while every one of them is on). */
export interface LayoutPart {
  path: string;
  label: string;
  locks: string[];
}

/** One choice of a setting picked from a fixed list. `value` is what the config stores. */
export interface LayoutOption {
  value: string | number;
  label: string;
  /** One plain line saying what the choice does ("" when none). */
  description: string;
  /** What an unset setting reads as (the panel writes "(Default)" after its label). */
  default: boolean;
}

/** An item (a setting, switch, group, action, status or link) in its parent's order. */
export interface LayoutNode {
  key: string;
  label: string;
  kind: string;
  /** What it is or does: the text the panel shows too ("" when none). */
  description: string;
  /** How to operate it on the dashboard only ("" when none); never a second description. */
  extra: string;
  /** The locks the item itself is drawn under (its first part's, else its group's). */
  locks: string[];
  /** A group's own master switch (its label is the bot's to draw: "Enabled"). */
  switch: LayoutPart | null;
  parts: LayoutPart[];
  items: LayoutNode[];
  /** The choices of a setting picked from a fixed list, in order ([] when none). */
  options: LayoutOption[];
  /** The names of the numbers and facts it shows, by key ({} when none). */
  readouts: Record<string, string>;
}

/** A top-level entry: one rail entry. `group` is the divider above it ("main" first). */
export interface LayoutFeature extends LayoutNode {
  type: "feature";
  group: string;
}

/** A heading between top-level entries. */
export interface LayoutDivider {
  type: "divider";
  key: string;
  label: string;
}

export type LayoutEntry = LayoutFeature | LayoutDivider;

export interface SettingsLayout {
  side: string;
  entries: LayoutEntry[];
  /** Master switch path -> the lock's label ("Would You Rather"). */
  locks: Record<string, string>;
}

/** The group of the entries above the first divider (`storage.layout.MAIN_GROUP`). */
export const MAIN_GROUP = "main";

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function asStrings(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((s): s is string => typeof s === "string") : [];
}

function asPart(v: unknown): LayoutPart | null {
  if (!isObject(v) || typeof v.path !== "string" || !v.path) return null;
  return { path: v.path, label: typeof v.label === "string" ? v.label : "", locks: asStrings(v.locks) };
}

function asOption(v: unknown): LayoutOption | null {
  if (!isObject(v) || typeof v.label !== "string" || !v.label) return null;
  if (typeof v.value !== "string" && !(typeof v.value === "number" && Number.isFinite(v.value))) return null;
  return {
    value: v.value,
    label: v.label,
    description: typeof v.description === "string" ? v.description : "",
    default: v.default === true,
  };
}

/** Key -> label; a label that is no text, or an empty one, is dropped. */
function asReadouts(v: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (isObject(v)) {
    for (const [key, label] of Object.entries(v)) if (typeof label === "string" && label) out[key] = label;
  }
  return out;
}

function asNode(v: unknown): LayoutNode | null {
  if (!isObject(v) || typeof v.key !== "string" || !v.key || typeof v.label !== "string") return null;
  return {
    key: v.key,
    label: v.label,
    kind: typeof v.kind === "string" ? v.kind : "setting",
    description: typeof v.description === "string" ? v.description : "",
    extra: typeof v.extra === "string" ? v.extra : "",
    locks: asStrings(v.locks),
    switch: v.switch == null ? null : asPart(v.switch),
    parts: Array.isArray(v.parts) ? v.parts.map(asPart).filter((p): p is LayoutPart => p !== null) : [],
    items: Array.isArray(v.items) ? v.items.map(asNode).filter((n): n is LayoutNode => n !== null) : [],
    options: Array.isArray(v.options) ? v.options.map(asOption).filter((o): o is LayoutOption => o !== null) : [],
    readouts: asReadouts(v.readouts),
  };
}

/**
 * The layout from a backend answer, or null when it is not one. Malformed entries, parts
 * and items are dropped rather than trusted, so a bad answer draws less, never throws.
 */
export function asSettingsLayout(raw: unknown): SettingsLayout | null {
  if (!isObject(raw) || !Array.isArray(raw.entries)) return null;
  const entries: LayoutEntry[] = [];
  for (const e of raw.entries) {
    if (!isObject(e)) continue;
    if (e.type === "divider") {
      if (typeof e.key === "string" && typeof e.label === "string") {
        entries.push({ type: "divider", key: e.key, label: e.label });
      }
      continue;
    }
    if (e.type !== "feature") continue;
    const node = asNode(e);
    if (node) entries.push({ ...node, type: "feature", group: typeof e.group === "string" ? e.group : MAIN_GROUP });
  }
  const locks: Record<string, string> = {};
  if (isObject(raw.locks)) {
    for (const [k, v] of Object.entries(raw.locks)) if (typeof v === "string") locks[k] = v;
  }
  return { side: typeof raw.side === "string" ? raw.side : "", entries, locks };
}

/** Every feature, in order. */
export function layoutFeatures(layout: SettingsLayout): LayoutFeature[] {
  return layout.entries.filter((e): e is LayoutFeature => e.type === "feature");
}

/** The feature with `key`, or undefined. */
export function findFeature(layout: SettingsLayout, key: string | null | undefined): LayoutFeature | undefined {
  return layoutFeatures(layout).find((f) => f.key === key);
}

/** Every node under (and including) `node`, depth first, in order. */
export function walkNodes(node: LayoutNode): LayoutNode[] {
  return [node, ...node.items.flatMap(walkNodes)];
}

/** The options of the item with `key` anywhere under `node` ([] when it has none). */
export function optionsOf(node: LayoutNode | null | undefined, key: string): LayoutOption[] {
  return (node ? walkNodes(node).find((n) => n.key === key)?.options : undefined) ?? [];
}

/** Options as the settings fields take them (`fields.tsx` `FieldOption`): value, label and,
 *  for one that has it, its description. */
function fieldOptions<V extends string | number>(
  options: LayoutOption[],
  ofType: (v: string | number) => v is V,
): [V, string, string?][] {
  const out: [V, string, string?][] = [];
  for (const o of options) {
    if (!ofType(o.value)) continue;
    out.push(o.description ? [o.value, o.label, o.description] : [o.value, o.label]);
  }
  return out;
}

/** The options of a setting stored as text, for `OptionSelect` / `MultiOptionField`. An
 *  option of the other type is left out, so a field never writes a value of the wrong type. */
export function textOptions(options: LayoutOption[]): [string, string, string?][] {
  return fieldOptions(options, (v): v is string => typeof v === "string");
}

/** The options of a setting stored as a number, for `OptionSelect`. */
export function numberOptions(options: LayoutOption[]): [number, string, string?][] {
  return fieldOptions(options, (v): v is number => typeof v === "number");
}

/** A stored value's own words, the raw value when no option holds it. */
export function optionText(options: LayoutOption[], value: string | number): string {
  return options.find((o) => o.value === value)?.label ?? String(value);
}

/**
 * The label of the readout `key` under the feature `featureKey`: the feature's own first,
 * then its items', depth first. `fallback` (the key itself by default) when the layout is
 * not loaded or declares no such feature or readout, so a page never breaks on a missing
 * declaration.
 */
export function readoutLabel(
  layout: SettingsLayout | null | undefined,
  featureKey: string,
  key: string,
  fallback: string = key,
): string {
  const feature = layout ? findFeature(layout, featureKey) : undefined;
  const owner = feature && walkNodes(feature).find((n) => Object.prototype.hasOwnProperty.call(n.readouts ?? {}, key));
  return owner ? owner.readouts[key] : fallback;
}

/**
 * The stored paths a rail entry saves, in order: each switch, then each part, depth first.
 * A link's parts are left out (a link leads to the page that saves them).
 */
export function savedPaths(feature: LayoutNode): string[] {
  const out: string[] = [];
  for (const node of walkNodes(feature)) {
    if (node.switch) out.push(node.switch.path);
    if (node.kind === "link") continue;
    for (const part of node.parts) out.push(part.path);
  }
  return Array.from(new Set(out));
}

/** Every label under a feature (its own, every item's and every part's), for a search. */
export function layoutLabels(feature: LayoutNode): string[] {
  const out: string[] = [];
  for (const node of walkNodes(feature)) {
    out.push(node.label);
    for (const part of node.parts) if (part.label) out.push(part.label);
  }
  return Array.from(new Set(out));
}

/**
 * What a search over one rail entry reads: every label (`layoutLabels`), then every
 * description and extra under the feature (its own, every item's), once each.
 */
export function layoutSearchText(feature: LayoutNode): string[] {
  const out = layoutLabels(feature);
  for (const node of walkNodes(feature)) {
    if (node.description) out.push(node.description);
    if (node.extra) out.push(node.extra);
  }
  return Array.from(new Set(out));
}

/**
 * The renderer keys a feature asks for, in drawing order: the feature itself and every
 * group (an optional intro), each switch (by its path), a part a feature or group stores
 * itself (by its path), and every other item (by its key). A bot's test compares these
 * with its renderers so a field is never left undrawn.
 */
export function rendererKeys(feature: LayoutNode): { key: string; optional: boolean }[] {
  const out: { key: string; optional: boolean }[] = [];
  const visit = (node: LayoutNode, top: boolean) => {
    const holder = top || node.kind === "group";
    if (holder) {
      out.push({ key: node.key, optional: true });
      if (node.switch) out.push({ key: node.switch.path, optional: false });
      for (const part of node.parts) out.push({ key: part.path, optional: false });
      for (const child of node.items) visit(child, false);
    } else {
      out.push({ key: node.key, optional: false });
    }
  };
  visit(feature, true);
  return out;
}
