/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useLayoutEffect, useRef } from "react";
import { useLocation, useNavigationType } from "react-router-dom";

/** The parts of a router location the scroll decision reads. */
export interface ScrollLocation {
  pathname: string;
  search: string;
  hash: string;
}

export interface ScrollResetOptions {
  /**
   * Query keys whose change counts as a new page even when the path stays the
   * same (TheCodex's settings entry switch `?s=`). A change in any other key
   * never scrolls. Default: none, so only a new path scrolls.
   */
  resetOnParams?: readonly string[];
}

function sameValues(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((value, i) => value === b[i]);
}

/**
 * Whether a navigation from `prev` to `next` should put the window back at the
 * top. Pure, so it can be tested without a router.
 *
 * - No `prev` (the first location after a load or reload): false, the browser
 *   keeps its own restored position.
 * - `POP` (back or forward): false, the browser restores where the member was.
 * - `next` has a hash: false, an in-page anchor.
 * - A new pathname: true.
 * - Same pathname: true only when one of `resetOnParams` changed value.
 */
export function shouldResetScroll(
  prev: ScrollLocation | null | undefined,
  next: ScrollLocation,
  navigationType: string,
  options: ScrollResetOptions = {},
): boolean {
  if (!prev) return false;
  if (navigationType === "POP") return false;
  if (next.hash && next.hash !== "#") return false;
  if (prev.pathname !== next.pathname) return true;
  const keys = options.resetOnParams ?? [];
  if (keys.length === 0 || prev.search === next.search) return false;
  const before = new URLSearchParams(prev.search);
  const after = new URLSearchParams(next.search);
  return keys.some((key) => !sameValues(before.getAll(key), after.getAll(key)));
}

function scrollWindowToTop() {
  if (typeof window === "undefined" || typeof window.scrollTo !== "function") return;
  try {
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  } catch {
    // A browser (or jsdom) that cannot scroll leaves the page where it is.
  }
}

interface ScrollToTopOnNavigateProps {
  /** See `ScrollResetOptions.resetOnParams`. */
  resetOnParams?: readonly string[];
}

const NO_PARAMS: readonly string[] = [];

/**
 * Puts the window back at the top when the member moves to another page, so a
 * page opened after scrolling down another one starts at its top instead of
 * halfway down. The dashboards scroll the window itself and a client-side
 * navigation leaves its position alone, which is why Overview could open
 * scrolled down after Settings.
 *
 * The rules are `shouldResetScroll`: never on the first location (a reload keeps
 * the browser's own restore), never on back or forward (the browser restores the
 * old position), never for a link to an in-page anchor, always for a new path,
 * and for the same path only when a query key named in `resetOnParams` changed.
 * The scroll is instant, before paint, and draws nothing: the previous location
 * lives in a ref, so it adds no state and no re-render.
 *
 * Place it once inside the router (`<BrowserRouter>`), outside `<Routes>`.
 * Opt-in: a dashboard that does not render it behaves exactly as before.
 * Added 2026-12-23.
 */
export function ScrollToTopOnNavigate({ resetOnParams = NO_PARAMS }: ScrollToTopOnNavigateProps) {
  const location = useLocation();
  const navigationType = useNavigationType();
  const previous = useRef<ScrollLocation | null>(null);
  // A plain string, so an inline `resetOnParams={["s"]}` does not re-run the effect.
  const paramsKey = JSON.stringify(resetOnParams);

  useLayoutEffect(() => {
    const next: ScrollLocation = {
      pathname: location.pathname,
      search: location.search,
      hash: location.hash,
    };
    const params = JSON.parse(paramsKey) as string[];
    if (shouldResetScroll(previous.current, next, navigationType, { resetOnParams: params })) {
      scrollWindowToTop();
    }
    previous.current = next;
  }, [location, navigationType, paramsKey]);

  return null;
}
