/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback, useEffect, useRef, useState } from "react";

/** Gap between two checks while watching. */
export const WATCH_INTERVAL_MS = 5_000;

/** A watch gives up after this long, whatever it has seen. */
export const WATCH_MAX_MS = 120_000;

export interface WatchOptions<T> {
  /**
   * Receives every answer that arrived. Never called for a failed check, so
   * whatever the caller shows stays the last good value.
   */
  onValue?: (value: T) => void;
  /**
   * Runs before each check, for example dropping a server's cached roles after a
   * permission grant. Awaited; a failure is ignored and the check still runs.
   */
  beforeEach?: () => unknown;
  /** Gap between checks (default `WATCH_INTERVAL_MS`). */
  intervalMs?: number;
  /** How long a watch lasts (default `WATCH_MAX_MS`), counted from the last `start()`. */
  maxMs?: number;
}

export interface Watch {
  /** True from `start()` until the watch has seen what it waited for, timed out or was stopped. */
  watching: boolean;
  /** Begin watching, or keep an ongoing watch going for another `maxMs`. */
  start: () => void;
  /** Stop now. An answer still on its way is dropped. */
  stop: () => void;
}

/**
 * Watch for a change the member is making somewhere else: after an invite or a
 * "Grant permissions" link is opened in a new tab, run `load` every
 * `intervalMs` until `done(answer)` is true, for at most `maxMs`.
 *
 * - The first check runs one interval after `start()` (the member is on Discord
 *   at that moment; an immediate check could not see anything new).
 * - Checks never overlap: the next one is scheduled when the previous one has
 *   ended, and a check due while an older one is still on its way waits.
 * - A failed check (a rejected `load`, or a `done` that throws) is silent: the
 *   watch goes on and nothing is handed to `onValue`.
 * - It stops as soon as `done` is true, on time-out, on `stop()`, and on unmount.
 *
 * `load`, `done` and the options are read fresh on every check, so inline
 * functions are fine and do not restart the watch.
 *
 * Opt-in (2026-12-20): a dashboard that imports nothing from here behaves exactly
 * as before. Pair it with the engine's `freshness` routes (refresh the member's own
 * server list, forget a server's cached roles) and `discord_cache.bot_guild_ids_with`
 * behind the bot's `GET /guilds`.
 */
export function useWatchUntil<T>(
  load: () => Promise<T>,
  done: (value: T) => boolean,
  options: WatchOptions<T> = {},
): Watch {
  const [watching, setWatching] = useState(false);

  const latest = useRef({ load, done, options });
  useEffect(() => {
    latest.current = { load, done, options };
  });

  const mounted = useRef(false);
  const watchingNow = useRef(false);
  const generation = useRef(0);
  const deadline = useRef(0);
  const inFlight = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const clearTimer = () => {
    if (timer.current !== undefined) {
      clearTimeout(timer.current);
      timer.current = undefined;
    }
  };

  const end = useCallback(() => {
    generation.current += 1;
    clearTimer();
    watchingNow.current = false;
    if (mounted.current) setWatching(false);
  }, []);

  const interval = () => latest.current.options.intervalMs ?? WATCH_INTERVAL_MS;

  const tick = useCallback(
    async (gen: number) => {
      timer.current = undefined;
      if (gen !== generation.current || !mounted.current) return;
      if (inFlight.current) {
        // An older check (from before a stop and restart) is still on its way.
        timer.current = setTimeout(() => void tick(gen), interval());
        return;
      }
      const { load: loadNow, done: doneNow, options: opts } = latest.current;
      let finished = false;
      inFlight.current = true;
      try {
        if (opts.beforeEach) {
          try {
            await opts.beforeEach();
          } catch {
            // Ignored on purpose: the check itself still runs.
          }
        }
        const value = await loadNow();
        if (gen === generation.current && mounted.current) {
          opts.onValue?.(value);
          finished = doneNow(value);
        }
      } catch {
        // Silent on purpose: keep the last good value and check again.
      } finally {
        inFlight.current = false;
      }
      if (gen !== generation.current || !mounted.current) return;
      if (finished || Date.now() >= deadline.current) {
        end();
        return;
      }
      timer.current = setTimeout(() => void tick(gen), interval());
    },
    [end],
  );

  const start = useCallback(() => {
    deadline.current = Date.now() + (latest.current.options.maxMs ?? WATCH_MAX_MS);
    if (watchingNow.current) return; // already watching: the deadline moved, nothing else
    watchingNow.current = true;
    if (mounted.current) setWatching(true);
    const gen = ++generation.current;
    timer.current = setTimeout(() => void tick(gen), interval());
  }, [tick]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      generation.current += 1;
      watchingNow.current = false;
      clearTimer();
    };
  }, []);

  return { watching, start, stop: end };
}
