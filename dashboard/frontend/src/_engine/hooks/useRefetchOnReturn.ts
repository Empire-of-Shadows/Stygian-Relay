/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useEffect, useRef, type Dispatch, type SetStateAction } from "react";

/**
 * Shortest gap between two background refetches. The dashboard engine asks
 * Discord for a fresh bot server list at most once per 15 s
 * (`discord_cache._GUILDS_MIN_REFRESH`), so a quicker refetch could not see
 * anything newer.
 */
export const RETURN_REFETCH_MIN_MS = 15_000;

/** Same JSON, same value: an unchanged answer keeps the state object as it is. */
function sameJson(a: unknown, b: unknown): boolean {
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

/**
 * Load a value again when the member comes back to the tab.
 *
 * Fires on `visibilitychange` to visible and on window `focus`, at most once per
 * `minIntervalMs` (both events usually arrive together; one request covers both).
 * A return that lands inside that window is not dropped (2026-12-20): one trailing
 * reload is scheduled for the moment the window ends, and runs then if the tab is
 * still visible. Without it, a member who came back from an invite a few seconds
 * after the page loaded saw the old list until their next return.
 * It never runs on mount: the page's own first load does that.
 *
 * Only `setValue` is touched, and only when the answer differs from what is
 * shown, so an unchanged list re-renders nothing. A failed refetch is silent and
 * keeps what is on screen; no page error, no loading flag. An answer that
 * arrives after unmount is dropped.
 *
 * Pass a stable `load` (for example `api.guilds`) and a state setter.
 *
 * Opt-in: a dashboard that imports nothing from here behaves exactly as before.
 * Promoted from TheCodex's own copy (2026-12-20).
 */
export function useRefetchOnReturn<T>(
  load: () => Promise<T>,
  setValue: Dispatch<SetStateAction<T>>,
  minIntervalMs: number = RETURN_REFETCH_MIN_MS,
): void {
  const lastRun = useRef(0);

  useEffect(() => {
    let alive = true;
    let inFlight = false;
    let trailing: ReturnType<typeof setTimeout> | undefined;

    const run = () => {
      if (!alive || document.visibilityState !== "visible") return;
      const now = Date.now();
      const wait = minIntervalMs - (now - lastRun.current);
      if (wait > 0) {
        // Inside the window (a reload in flight is inside it too, as lastRun is
        // stamped when it starts): one trailing run at the end, never more.
        if (trailing === undefined) {
          trailing = setTimeout(() => {
            trailing = undefined;
            run();
          }, wait);
        }
        return;
      }
      if (inFlight) return;
      lastRun.current = now;
      inFlight = true;
      load()
        .then((next) => {
          if (!alive) return;
          setValue((prev) => (sameJson(prev, next) ? prev : next));
        })
        .catch(() => {
          // Silent on purpose: keep what is shown and try again on the next return.
        })
        .finally(() => {
          inFlight = false;
        });
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible") run();
    };

    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("focus", run);
    return () => {
      alive = false;
      if (trailing !== undefined) clearTimeout(trailing);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("focus", run);
    };
  }, [load, setValue, minIntervalMs]);
}
