/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import type { ReactNode } from "react";
import { useWatchUntil } from "../../hooks/useWatchUntil";

interface WatchedLinkProps<T> {
  /** The invite or grant link (Discord's authorize page). Opens in a new tab. */
  href: string;
  /** What to check, for example the bot's `api.guilds`. */
  load: () => Promise<T>;
  /** True once the change has landed: the bot is in the server, the permission is held. */
  done: (value: T) => boolean;
  /** Receives each answer (for example a state setter); never a failed one. */
  onValue?: (value: T) => void;
  /**
   * For a grant link: called before each check, so the server's cached roles and
   * the bot's member record are read again (the engine's `forget-cache` route).
   * For an invite, leave it out, or pass the session server-list refresh.
   */
  forget?: () => Promise<unknown>;
  className?: string;
  /** The link text. */
  children: ReactNode;
  /** Shown instead of `children` while the watch runs, if given. */
  watchingChildren?: ReactNode;
}

/**
 * A link that opens an invite or a permission grant in a new tab and then
 * watches for the change (`useWatchUntil`: every 5 s, for up to 2 minutes,
 * stopping as soon as `done` is true), so the page updates without the member
 * reloading it. Pressing it again during a watch keeps the same watch going.
 *
 * Opt-in (2026-12-20): nothing changes for a dashboard that does not use it.
 */
export function WatchedLink<T>({
  href,
  load,
  done,
  onValue,
  forget,
  className,
  children,
  watchingChildren,
}: WatchedLinkProps<T>) {
  const { watching, start } = useWatchUntil<T>(load, done, { onValue, beforeEach: forget });
  return (
    <a
      className={className}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={() => start()}
      onAuxClick={(event) => {
        if (event.button === 1) start(); // middle click opens a new tab too
      }}
      aria-busy={watching || undefined}
      data-watching={watching ? "true" : undefined}
    >
      {watching && watchingChildren !== undefined ? watchingChildren : children}
    </a>
  );
}
