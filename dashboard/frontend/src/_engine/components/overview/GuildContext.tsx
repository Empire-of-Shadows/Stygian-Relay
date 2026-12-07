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
  useState,
  type ReactNode,
} from "react";
import type { Guild } from "../../api/types";

interface GuildContextValue {
  guilds: Guild[];
  loading: boolean;
  botName: string;
  refresh: () => void;
}

const GuildContext = createContext<GuildContextValue>({
  guilds: [],
  loading: false,
  botName: "The bot",
  refresh: () => {},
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
    }),
    [externalGuilds, fetchedGuilds, loading, botName, refresh],
  );

  return <GuildContext.Provider value={value}>{children}</GuildContext.Provider>;
}

export function useGuilds(): GuildContextValue {
  return useContext(GuildContext);
}
