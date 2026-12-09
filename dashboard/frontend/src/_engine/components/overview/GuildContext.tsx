/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { Guild } from "../../api/types";

interface GuildContextValue {
  guilds: Guild[];
  loading: boolean;
  botName: string;
  refresh: () => void;
  /**
   * Leave guard, part 1: a page with unsaved edits registers here while it is
   * dirty (through `useUnsavedGuard`) and calls the returned function to take
   * the registration back. Pages normally use the hook, not this.
   */
  registerUnsaved: () => () => void;
  /**
   * Leave guard, part 2: true while any mounted page has unsaved edits. The
   * server picker asks this before switching server, because a switch remounts
   * the page and the draft is gone.
   */
  hasUnsavedChanges: () => boolean;
}

const GuildContext = createContext<GuildContextValue>({
  guilds: [],
  loading: false,
  botName: "The bot",
  refresh: () => {},
  registerUnsaved: () => () => {},
  hasUnsavedChanges: () => false,
});

interface GuildProviderProps {
  /** Bot display name passed into pickerMeta() ("TheHost", "The Decree", etc.). */
  botName: string;
  /** Fetch function used when guilds are not supplied externally. */
  fetchGuilds?: () => Promise<Guild[]>;
  /** Externally-managed guild list (e.g. when App.tsx already fetches guilds). */
  guilds?: Guild[];
  /** When false, skips fetching until the user is signed in. Defaults to true. */
  enabled?: boolean;
  children: ReactNode;
}

/**
 * Shared guild list across all dashboard pages so PersistentServerPicker stays
 * mounted and populated as the user moves between /me, /me/guilds/:id/*, and
 * /settings/guilds/:id/*.
 */
export function GuildProvider({
  botName,
  fetchGuilds,
  guilds: externalGuilds,
  enabled = true,
  children,
}: GuildProviderProps) {
  const [fetchedGuilds, setFetchedGuilds] = useState<Guild[]>([]);
  const [loading, setLoading] = useState(false);
  const [tick, setTick] = useState(0);

  const refresh = useCallback(() => setTick((n) => n + 1), []);

  // One token per dirty page. Held in a ref, not state: registering must not
  // re-render every consumer of the guild list, and the picker only reads it at
  // the moment of a switch.
  const unsaved = useRef(new Set<symbol>());
  const registerUnsaved = useCallback(() => {
    const token = Symbol("unsaved");
    unsaved.current.add(token);
    return () => {
      unsaved.current.delete(token);
    };
  }, []);
  const hasUnsavedChanges = useCallback(() => unsaved.current.size > 0, []);

  useEffect(() => {
    if (externalGuilds !== undefined || !fetchGuilds || !enabled) return;
    let alive = true;
    setLoading(true);
    fetchGuilds()
      .then((list) => {
        if (alive) setFetchedGuilds(list);
      })
      .catch(() => {
        // Keep last known list rather than flashing empty on a transient error.
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [externalGuilds, fetchGuilds, enabled, tick]);

  const value = useMemo<GuildContextValue>(
    () => ({
      guilds: externalGuilds ?? fetchedGuilds,
      loading,
      botName,
      refresh,
      registerUnsaved,
      hasUnsavedChanges,
    }),
    [externalGuilds, fetchedGuilds, loading, botName, refresh, registerUnsaved, hasUnsavedChanges],
  );

  return <GuildContext.Provider value={value}>{children}</GuildContext.Provider>;
}

export function useGuilds(): GuildContextValue {
  return useContext(GuildContext);
}

/**
 * Tell the server picker this page has unsaved edits.
 *
 * Pass the page's own dirty flag. While it is true the picker asks before
 * switching server ("Discard and switch" or "Stay"); while it is false, or once
 * the page unmounts, the registration is gone and a switch happens at once. A
 * page that never calls this is never guarded. It does not touch the page's own
 * guards (a settings rail, beforeunload): it only covers the server switch.
 */
export function useUnsavedGuard(dirty: boolean): void {
  const { registerUnsaved } = useContext(GuildContext);
  useEffect(() => {
    if (!dirty) return;
    return registerUnsaved();
  }, [dirty, registerUnsaved]);
}
