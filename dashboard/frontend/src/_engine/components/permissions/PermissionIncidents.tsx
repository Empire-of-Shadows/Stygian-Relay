/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback, useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { incidentsDetail, incidentsFor } from "../../api/permissions";
import type { PermissionIncidentsResponse } from "../../api/permissions";
import { fetchPermissionIncidents } from "../../api/permissionRoutes";
import { PermissionProblem } from "./PermissionProblem";
import type { ChannelNames } from "./PermissionProblem";
import { useRefetchOnReturn } from "../../hooks/useRefetchOnReturn";

/*
 * What the bot was refused while running: its open permission incidents, recorded by the
 * bot (its PermissionIncidents collection) and read through the engine's
 * GET /api/guilds/{id}/permission-incidents (backend `make_permission_router`), admin
 * only. The texts are the panel's own, shown through PermissionProblem, so nothing here
 * is set as HTML. Promoted from TheHost's and TheCodex's own copies (2026-12-21, owner
 * ruling "no drift"); a per-target record is headed with its target ("Info Board
 * (@Members)"), and a list filtered to some features asks only for what those lack when
 * the backend gives each record its own link (`record_grant_urls`).
 *
 * The list loads once per server, again when the admin comes back to the tab, after
 * a Grant permissions press until the shown incidents are gone, and whenever the page
 * calls the hook's `refresh` (2026-12-21, B8: after every save that went through, since
 * a save can close incidents). A failed read shows nothing: this notice is additive and
 * must never cost a page.
 */

/** A server's open incidents, or null while unknown (not loaded, failed, no server yet,
 *  or `enabled` false), its setter, and `refresh` (2026-12-21, B8): read the list again
 *  now; a failed read keeps what is shown. */
export function usePermissionIncidents(
  guildId: string,
  enabled = true,
): [
  PermissionIncidentsResponse | null,
  Dispatch<SetStateAction<PermissionIncidentsResponse | null>>,
  () => Promise<void>,
] {
  const [incidents, setIncidents] = useState<PermissionIncidentsResponse | null>(null);
  useEffect(() => {
    if (!enabled || !guildId) {
      setIncidents(null);
      return;
    }
    let alive = true;
    fetchPermissionIncidents(guildId)
      .then((r) => { if (alive) setIncidents(r); })
      .catch(() => { if (alive) setIncidents(null); });
    return () => { alive = false; };
  }, [guildId, enabled]);
  const reload = useCallback(
    (): Promise<PermissionIncidentsResponse | null> =>
      enabled && guildId ? fetchPermissionIncidents(guildId) : Promise.resolve(null),
    [guildId, enabled],
  );
  useRefetchOnReturn(reload, setIncidents);
  // The server shown now: an answer for a server the page has since left is dropped.
  const shown = useRef(guildId);
  shown.current = guildId;
  const refresh = useCallback(async (): Promise<void> => {
    if (!enabled || !guildId) return;
    const asked = guildId;
    try {
      const next = await reload();
      if (shown.current === asked) setIncidents(next);
    } catch {
      // Only a notice: a failed read keeps what is shown.
    }
  }, [reload, enabled, guildId]);
  return [incidents, setIncidents, refresh];
}

/**
 * The open incidents of a server (or of some of its features), each with its text, and
 * a Grant permissions button when one of them is missing a server-wide permission.
 * Draws nothing when there is none.
 */
export function PermissionIncidents({
  guildId,
  incidents,
  onIncidents,
  features,
  channelNames,
  className,
}: {
  guildId: string;
  incidents: PermissionIncidentsResponse | null;
  onIncidents: (next: PermissionIncidentsResponse | null) => void;
  /** Manifest feature keys this notice is about; omitted means every feature. */
  features?: readonly string[];
  channelNames?: ChannelNames;
  /** The class of the notice (a bot keeps its own, for example "host-permission-incidents"). */
  className?: string;
}) {
  const detail = incidentsDetail(incidentsFor(incidents, features));
  if (!detail) return null;
  return (
    <PermissionProblem<PermissionIncidentsResponse>
      className={className ?? "eos-permission-incidents"}
      detail={detail}
      guildId={guildId}
      load={() => fetchPermissionIncidents(guildId)}
      done={(next) => incidentsDetail(incidentsFor(next, features)) === null}
      onValue={onIncidents}
      channelNames={channelNames}
    />
  );
}
