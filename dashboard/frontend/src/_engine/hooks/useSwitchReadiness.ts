/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchSwitchReadiness } from "../api/permissionRoutes";
import type { SwitchReadinessResponse } from "../api/permissions";

export interface SwitchReadinessState {
  /** The last answer, or null before the first one (or when it failed: nothing is greyed out). */
  readiness: SwitchReadinessResponse | null;
  /** Read the answer again (after a save); resolves to the new answer. */
  reload: () => Promise<SwitchReadinessResponse>;
  /** Store an answer read elsewhere (a Grant permissions watch's `onValue`). */
  set: (value: SwitchReadinessResponse) => void;
}

/**
 * The server's switch readiness (round E1, 2026-12-22, opt-in): read once per server, and
 * again on `reload`. A failed read leaves the last answer (null at first), so a page never
 * greys out a switch because the check could not run; the save's own refusal still holds.
 * `fetch` overrides the engine route (tests, or a dashboard mounting it elsewhere).
 *
 * Round E3 (2026-12-22): the latest request wins. Every read is numbered, and an answer is
 * kept only when no read was started after it (an after-save reload racing a Grant watch's
 * poll, or two quick saves, never let an older answer overwrite a newer one); `set` counts
 * as the latest too. A dropped answer still resolves for its caller.
 */
export function useSwitchReadiness(
  guildId: string | null | undefined,
  fetch: (guildId: string) => Promise<SwitchReadinessResponse> = fetchSwitchReadiness,
): SwitchReadinessState {
  const [readiness, setReadiness] = useState<SwitchReadinessResponse | null>(null);
  const fetchRef = useRef(fetch);
  fetchRef.current = fetch;
  const current = useRef<string | null | undefined>(guildId);
  current.current = guildId;
  const latest = useRef(0);
  // Answers a newer read overtook: `set` ignores them too, because a Grant watch hands the
  // answer of its `load` (this `reload`) to `set` after `reload` dropped it.
  const stale = useRef(new WeakSet<SwitchReadinessResponse>());

  const reload = useCallback(async (): Promise<SwitchReadinessResponse> => {
    const id = current.current;
    if (!id) return { switches: {} };
    const ticket = ++latest.current;
    const value = await fetchRef.current(id);
    if (current.current === id && latest.current === ticket) setReadiness(value);
    else if (value && typeof value === "object") stale.current.add(value);
    return value;
  }, []);

  const set = useCallback((value: SwitchReadinessResponse) => {
    if (value && typeof value === "object" && stale.current.has(value)) return;
    latest.current += 1;
    setReadiness(value);
  }, []);

  useEffect(() => {
    latest.current += 1;
    setReadiness(null);
    if (!guildId) return;
    reload().catch(() => undefined);
  }, [guildId, reload]);

  return { readiness, reload, set };
}
