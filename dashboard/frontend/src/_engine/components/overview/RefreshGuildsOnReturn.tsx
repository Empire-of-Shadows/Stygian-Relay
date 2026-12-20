/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback } from "react";
import { useGuilds } from "./GuildContext";
import { useRefetchOnReturn } from "../../hooks/useRefetchOnReturn";

const ignoreResult = () => {};

/**
 * Reloads the shared server list (the picker at the top of a server's pages)
 * when the member comes back to the tab, so a server the bot was just added to
 * stops reading "not added" there too. Same throttle as the pages' own refetch.
 * Draws nothing; the provider keeps its last list if the reload fails.
 *
 * Place it once inside `GuildProvider`. Opt-in: a dashboard that does not
 * render it behaves exactly as before. Note that `refresh()` sets the
 * provider's `loading` flag while the reload runs, so check what reads
 * `useGuilds().loading` before adding it to a dashboard.
 * Promoted from TheCodex's `App.tsx` (2026-12-20).
 */
export function RefreshGuildsOnReturn() {
  const { refresh } = useGuilds();
  const reload = useCallback(async () => {
    refresh();
    return null;
  }, [refresh]);
  useRefetchOnReturn<null>(reload, ignoreResult);
  return null;
}
