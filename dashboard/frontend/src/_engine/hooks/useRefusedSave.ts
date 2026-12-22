/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback, useRef, useState } from "react";
import { permissionDetail, resendRefused } from "../api/permissions";
import type { PermissionDetail } from "../api/permissions";

/** A save refused over the bot's permissions: what the page sent (its own record) and the
 *  engine's 422 detail, shown through `PermissionProblem`. */
export type Refusal<K> = K & { detail: PermissionDetail };

export interface RefusedSaveOptions<K, V> {
  /**
   * True while the page still holds exactly what `refused` sent. Read at every retry, so
   * a Grant watch never sends a later draft behind the admin's back: an edit made since
   * stops the re-sending.
   */
  unchanged: (refused: K) => boolean;
  /** Send `refused` again: the page's own save, so a retry never widens what it writes. */
  send: (refused: K) => Promise<V>;
  /** True when two records are the same refused save (a refused retry's new detail only
   *  replaces the refusal it was sent for). */
  same: (a: K, b: K) => boolean;
}

export interface RefusedSave<K, V> {
  /** The refusal shown now, or null. */
  refusal: Refusal<K> | null;
  /**
   * Take a failed save: when `error` carries the engine's permission detail, it becomes
   * the refusal shown for `refused` and is returned; any other error changes nothing and
   * gives null (the page shows its own error line).
   */
  refuse: (error: unknown, refused: K) => PermissionDetail | null;
  /** Show no refusal. */
  clear: () => void;
  /**
   * What the Grant permissions button checks (`PermissionProblem`'s `load`): the same save
   * sent again, only while `unchanged` (otherwise it rejects, which the watch reads as "not
   * yet"). Refused again, the NEW detail replaces the shown one (its Grant button goes once
   * a grant no longer helps, which ends the re-sending, round D1 B9) and it rejects.
   */
  retry: (refusal: Refusal<K>) => () => Promise<V>;
}

/**
 * The refused-save state of a page whose save can be refused over the bot's permissions
 * (2026-12-22, promoted from TheCodex's and TheHost's AdminSettingsPage and TheCodex's
 * BuilderPage, owner ruling "no drift"). The page keeps its own save and layout; this owns
 * the refusal, the retry guard and the stale-answer guard. `usePermissionSave` builds the
 * settings pages' version on it.
 *
 * The options are read fresh at every call, so inline functions are fine.
 */
export function useRefusedSave<K extends object, V>(options: RefusedSaveOptions<K, V>): RefusedSave<K, V> {
  const [refusal, setRefusal] = useState<Refusal<K> | null>(null);
  // The newest options, read by a grant watch that outlives the render it started in.
  const latest = useRef(options);
  latest.current = options;

  const refuse = useCallback((error: unknown, refused: K): PermissionDetail | null => {
    const detail = permissionDetail(error);
    if (detail) setRefusal({ ...refused, detail });
    return detail;
  }, []);

  const clear = useCallback(() => setRefusal(null), []);

  const retry = (shown: Refusal<K>) => async (): Promise<V> => {
    const { unchanged, send } = latest.current;
    if (!unchanged(shown)) throw new Error("The page changed since the refused save.");
    return resendRefused(
      () => send(shown),
      (detail) => setRefusal((prev) => (prev && latest.current.same(prev, shown) ? { ...prev, detail } : prev)),
    );
  };

  return { refusal, refuse, clear, retry };
}
