/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { Fragment, type ReactNode } from "react";
import type { LayoutFeature, LayoutNode, LayoutOption, LayoutPart } from "../../api/layout";
import { LockedSettings, type LockedReduction } from "../permissions/SwitchReadiness";
import { FRow, Fieldset } from "./fields";

/*
 * One rail entry's form, drawn from the bot's settings layout (round G1b, 2026-12-23, owner
 * rulings: the panel and the dashboard list the same settings in the same order with the
 * panel's names, declared once).
 *
 * The layout decides the order, the groups and the names; the bot decides only what each
 * field looks like, through `renderers` keyed by:
 *   - a feature's or a group's key: an optional intro, drawn first in its block;
 *   - a switch's path ("wyr.enabled"): the feature's or group's master switch;
 *   - a part's path, for a value a feature or group stores itself ("tag_tracker.role_id");
 *   - an item's key, for every other item ("wyr_channel").
 * A renderer returns pieces: a `field` (drawn two up in a row with the fields beside it),
 * a `full` field (a row of its own) or a `block` (a note, a paragraph, a link). It may add
 * `reductions`, the ways out of a lock it sits under (round E3), given to that lock.
 *
 * Blocks: a group is a `Fieldset` titled with its layout label. At the top level, each run
 * of items that are not groups is one untitled `Fieldset`, the feature's switch first.
 *
 * Locks: every part carries the master switches whose settings lock covers it (the
 * backend's `layout_payload`, from the permission manifest). A run of consecutive pieces
 * under the same lock is wrapped in one `LockedSettings` labelled with the lock's label,
 * and a block (a group, or a top-level run) whose every unit sits under one lock goes
 * INSIDE it, so with `hides` (round F2) its title goes too and the page shows only the
 * switch. Nested locks nest. Nothing here decides a lock is on or off: `switchOn` reads
 * the page's draft.
 */

/** One piece of a field's drawing. */
export type LayoutPiece = { field: ReactNode } | { full: ReactNode } | { block: ReactNode };

/** What a renderer draws: its pieces, and the ways out of the lock it sits under. */
export interface LayoutUnit {
  pieces: LayoutPiece[];
  reductions?: LockedReduction[];
}

/** What a renderer is drawing, with the layout's names: an item (its label and parts), a
 *  part a feature or group stores itself, a switch (label "": the bot names it), or an
 *  intro (the feature's or group's label). Draw `label`, never a name of your own.
 *
 *  Round J1 (2026-12-24): `description` is the layout's shared description of an item or an
 *  intro's feature or group (the text the panel shows too) and `extra` the dashboard's own
 *  operating text, both "" when none and always "" for a part or a switch (they have no
 *  description of their own). Draw them with `LayoutText`, never a description of your own.
 *
 *  Round J2 (2026-12-25): `options` are an item's choices as the panel offers them, [] when
 *  the layout declares none and for a part, a switch or an intro. Never a list of your own. */
export interface LayoutTarget {
  key: string;
  label: string;
  parts: LayoutPart[];
  description: string;
  extra: string;
  options: LayoutOption[];
}

export type LayoutRender = (target: LayoutTarget) => LayoutUnit | LayoutPiece | LayoutPiece[] | null | undefined;

export type LayoutRenderers = Record<string, LayoutRender | undefined>;

export interface LayoutFormProps {
  feature: LayoutFeature;
  /** Master switch path -> the lock's label (the payload's `locks`). */
  locks: Record<string, string>;
  renderers: LayoutRenderers;
  /** Whether a master switch is on in the page's draft. */
  switchOn: (path: string) => boolean;
  /** Round F2: a locked run draws nothing at all while its switch is off. */
  hides?: boolean;
}

interface Unit {
  id: string;
  locks: string[];
  pieces: LayoutPiece[];
  reductions: LockedReduction[];
}

function normalize(out: ReturnType<LayoutRender>): { pieces: LayoutPiece[]; reductions: LockedReduction[] } {
  if (!out) return { pieces: [], reductions: [] };
  if (Array.isArray(out)) return { pieces: out, reductions: [] };
  if ("pieces" in out) return { pieces: out.pieces, reductions: out.reductions ?? [] };
  return { pieces: [out], reductions: [] };
}

function render(
  renderers: LayoutRenderers,
  target: LayoutTarget,
  id: string,
  locks: string[],
): Unit | null {
  const fn = renderers[target.key];
  if (!fn) return null;
  const { pieces, reductions } = normalize(fn(target));
  if (pieces.length === 0 && reductions.length === 0) return null;
  return { id, locks, pieces, reductions };
}

/** The longest lock list every unit starts with. */
function commonPrefix(lists: string[][]): string[] {
  if (lists.length === 0) return [];
  const out: string[] = [];
  for (let i = 0; ; i++) {
    const lock = lists[0][i];
    if (lock === undefined || !lists.every((l) => l[i] === lock)) return out;
    out.push(lock);
  }
}

function strip(unit: Unit, n: number): Unit {
  return { ...unit, locks: unit.locks.slice(n) };
}

function pieceContent(piece: LayoutPiece): ReactNode {
  return "field" in piece ? piece.field : "full" in piece ? piece.full : piece.block;
}

/** Pieces in order: consecutive fields share one two-up row; full fields get a row each. */
function drawPieces(units: Unit[], keyBase: string): ReactNode[] {
  const out: ReactNode[] = [];
  let row: ReactNode[] = [];
  let n = 0;
  const flush = () => {
    if (row.length) out.push(<FRow key={`${keyBase}:row${n++}`}>{row}</FRow>);
    row = [];
  };
  units.forEach((unit) => {
    unit.pieces.forEach((piece, i) => {
      const k = `${unit.id}:${i}`;
      if ("field" in piece) {
        row.push(<Fragment key={k}>{piece.field}</Fragment>);
        return;
      }
      flush();
      out.push("full" in piece
        ? <FRow full key={k}>{piece.full}</FRow>
        : <Fragment key={k}>{pieceContent(piece)}</Fragment>);
    });
  });
  flush();
  return out;
}

export function LayoutForm({ feature, locks, renderers, switchOn, hides }: LayoutFormProps) {
  /** Units in order, each run under one lock wrapped once (recursively for nested locks). */
  const drawUnits = (units: Unit[], keyBase: string): ReactNode[] => {
    const out: ReactNode[] = [];
    let i = 0;
    while (i < units.length) {
      const lead = units[i].locks[0];
      let j = i;
      while (j < units.length && units[j].locks[0] === lead) j++;
      const run = units.slice(i, j);
      if (lead === undefined) {
        out.push(...drawPieces(run, `${keyBase}:${i}`));
      } else {
        const reductions = run.filter((u) => u.locks.length === 1).flatMap((u) => u.reductions);
        out.push(
          <LockedSettings
            key={`${keyBase}:lock${i}:${lead}`}
            locked={!switchOn(lead)}
            label={locks[lead] ?? lead}
            hides={hides}
            reductions={reductions}
          >
            {drawUnits(run.map((u) => strip(u, 1)), `${keyBase}:${lead}`)}
          </LockedSettings>,
        );
      }
      i = j;
    }
    return out;
  };

  /** A titled or untitled block: inside the lock every unit shares, when they share one. */
  const block = (id: string, title: string | undefined, intro: Unit | null, units: Unit[], outer: string[]): Unit | null => {
    if (!intro && units.length === 0) return null;
    const prefix = units.length ? commonPrefix(units.map((u) => u.locks)) : outer;
    const inner = [
      ...(intro ? [strip(intro, Math.min(prefix.length, intro.locks.length))] : []),
      ...units.map((u) => strip(u, prefix.length)),
    ];
    return {
      id,
      locks: prefix,
      pieces: [{ block: <Fieldset key={id} title={title}>{drawUnits(inner, id)}</Fieldset> }],
      reductions: inner.filter((u) => u.locks.length === 0).flatMap((u) => u.reductions),
    };
  };

  const partTarget = (part: LayoutPart): LayoutTarget => ({
    key: part.path, label: part.label, parts: [part], description: "", extra: "", options: [],
  });
  const nodeTarget = (node: LayoutNode): LayoutTarget => ({
    key: node.key, label: node.label, parts: node.parts,
    description: node.description ?? "", extra: node.extra ?? "", options: node.options ?? [],
  });
  const switchUnit = (part: LayoutPart | null): Unit[] => {
    if (!part) return [];
    const u = render(renderers, partTarget(part), part.path, part.locks);
    return u ? [u] : [];
  };
  const partUnits = (node: LayoutNode): Unit[] =>
    node.parts.flatMap((part) => {
      const u = render(renderers, partTarget(part), part.path, part.locks);
      return u ? [u] : [];
    });

  /** What a node adds inside its parent's block. */
  const nodeUnits = (node: LayoutNode, path: string): Unit[] => {
    if (node.kind !== "group") {
      const u = render(renderers, nodeTarget(node), path, node.locks);
      return u ? [u] : [];
    }
    const intro = render(renderers, nodeTarget(node), `${path}:intro`, node.locks);
    const inner = [
      ...switchUnit(node.switch),
      ...partUnits(node),
      ...node.items.flatMap((child) => nodeUnits(child, `${path}/${child.key}`)),
    ];
    const b = block(path, node.label, intro, inner, node.locks);
    return b ? [b] : [];
  };

  // The top level: the feature's intro, switch and own parts, then each item. A group is a
  // block of its own; each run of the other items is one untitled block.
  const top: Unit[] = [];
  let loose: Unit[] = [];
  let looseIntro: Unit | null = render(renderers, nodeTarget(feature), `${feature.key}:intro`, []);
  let runs = 0;
  const flushLoose = () => {
    const b = block(`${feature.key}:run${runs++}`, undefined, looseIntro, loose, []);
    if (b) top.push(b);
    loose = [];
    looseIntro = null;
  };
  loose.push(...switchUnit(feature.switch), ...partUnits(feature));
  for (const item of feature.items) {
    if (item.kind === "group") {
      flushLoose();
      top.push(...nodeUnits(item, `${feature.key}/${item.key}`));
    } else {
      loose.push(...nodeUnits(item, `${feature.key}/${item.key}`));
    }
  }
  flushLoose();

  return <>{drawUnits(top, feature.key)}</>;
}
