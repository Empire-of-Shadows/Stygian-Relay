import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate } from "react-router-dom";
import {
  ApiError,
  STAFF_STATS_PERMISSION,
  api,
  isRelayStaff,
  staffPermissions,
} from "../api/client";
import type {
  StaffServer,
  StaffServerList as StaffServerListData,
  StaffSummary,
  StaffUsage,
  UsageWindowDays,
} from "../api/types";
import { formatCount } from "../_engine/format";
import { DashHero } from "../_engine/components/DashHero";
import PageSkeleton from "../_engine/components/PageSkeleton";
import SignalStrip, { type Signal } from "../_engine/components/overview/SignalStrip";
import NeedsAttention from "../components/staff/NeedsAttention";
import StaffServerList from "../components/staff/StaffServerList";
import UsagePanel from "../components/staff/UsagePanel";
import { serverLabel } from "../components/staff/ServerIcon";

/*
 * The staff dashboard (owner ruling 2026-12-06).
 *
 * Empire of Shadows staff hold named permissions, and this page shows each
 * person only what theirs open:
 *
 * - every Relay staff member: the bot's server and member counts, plus "Needs
 *   attention" whenever the server returns responsibilities they hold;
 * - `relay.stats`: the server list (names, icons, member counts, and 30-day
 *   uses per server) and how often each command and button is used, per server
 *   and overall. Never anything about what one member does.
 *
 * Anyone else who opens /staff gets the app's normal not-found behaviour (sent
 * to /me), whether the permission list says no or the server answers the
 * summary with a 404. Hiding the page is not the gate: the server refuses every
 * staff route to everyone without the permission.
 *
 * Each section loads on its own and fails on its own, so one failed call never
 * blanks the page. Figures the bot has not recorded yet read "not known yet".
 */

interface Loadable<T> {
  data: T | null;
  loading: boolean;
  failed: boolean;
}

const START: Loadable<never> = { data: null, loading: true, failed: false };

/**
 * Run one section's request into its own state. While it runs the section keeps
 * what it showed (a Refresh does not flash). A failure clears it, so the section
 * says it could not be loaded rather than passing old figures off as current.
 * `current()` is false once the answer is no longer wanted (the page closed, or
 * a newer request replaced this one). A 404 is reported to `on404`.
 */
async function load<T>(
  request: () => Promise<T>,
  set: (update: (prev: Loadable<T>) => Loadable<T>) => void,
  current: () => boolean,
  on404?: () => void,
): Promise<void> {
  set((prev) => ({ ...prev, loading: true }));
  try {
    const data = await request();
    if (current()) set(() => ({ data, loading: false, failed: false }));
  } catch (e) {
    if (!current()) return;
    if (on404 && e instanceof ApiError && e.status === 404) on404();
    set(() => ({ data: null, loading: false, failed: true }));
  }
}

function heroSentence(stats: boolean): string {
  if (stats) {
    return (
      "You can see server-level figures for every server Stygian Relay is in: names, member " +
      "counts and how often each command and button is used. Nothing here shows what any " +
      "one member does."
    );
  }
  return "Your staff tools for Stygian Relay.";
}

/** A headline figure, saying plainly when it is not known. */
function figure(
  key: string,
  label: string,
  value: number | null | undefined,
  failed: boolean,
): Signal {
  if (typeof value === "number") return { key, value: formatCount(value), label };
  return { key, value: "-", label: failed ? `${label}, not loaded` : `${label}, not known yet` };
}

export function StaffPage() {
  // null while we find out; false sends the visitor away as an unknown page would.
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [permissions, setPermissions] = useState<string[]>([]);
  const holdsStats = permissions.includes(STAFF_STATS_PERMISSION);

  const [summary, setSummary] = useState<Loadable<StaffSummary>>(START);
  const [servers, setServers] = useState<Loadable<StaffServerListData>>(START);
  const [usage, setUsage] = useState<Loadable<StaffUsage>>(START);
  // The headline's "uses in the last 30 days", everywhere, whatever the Usage
  // section is showing.
  const [usage30, setUsage30] = useState<Loadable<StaffUsage>>(START);

  const [days, setDays] = useState<UsageWindowDays>(30);
  const [selected, setSelected] = useState<{ id: string; name: string } | null>(null);
  const [selectedFeature, setSelectedFeature] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const usageRef = useRef<HTMLElement>(null);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);
  const alive = useCallback(() => aliveRef.current, []);

  useEffect(() => {
    staffPermissions().then((list) => {
      if (!aliveRef.current) return;
      const mine = list.filter((p) => p.startsWith("relay."));
      setPermissions(mine);
      setAllowed(isRelayStaff(mine));
    });
  }, []);

  // Summary and the server list: on open and on every Refresh.
  useEffect(() => {
    if (!allowed) return;
    void load(api.staffSummary, setSummary, alive, () => setAllowed(false));
    if (holdsStats) {
      void load(api.staffServers, setServers, alive);
      void load(() => api.staffUsage(30), setUsage30, alive);
    }
  }, [allowed, holdsStats, refreshTick, alive]);

  // The Usage section follows its own window and server choice. It starts empty
  // on every change, so figures for the old window are never labelled with the
  // new one, and only the newest request may land.
  const usageSeq = useRef(0);
  useEffect(() => {
    if (!allowed || !holdsStats) return;
    const seq = ++usageSeq.current;
    setUsage(START);
    void load(
      () => api.staffUsage(days, selected?.id, selectedFeature),
      setUsage,
      () => aliveRef.current && seq === usageSeq.current,
    );
  }, [allowed, holdsStats, days, selected, selectedFeature, refreshTick]);

  function refresh() {
    setRefreshTick((n) => n + 1);
  }

  function pickServer(server: { id: string; name: string } | null) {
    setSelected(server);
    if (!server) return;
    // The Usage section sits below the list; bring it into view and hand it the
    // focus, so a keyboard or screen-reader user lands on what just changed.
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    usageRef.current?.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
    usageRef.current?.focus({ preventScroll: true });
  }

  if (allowed === false) return <Navigate to="/me" replace />;
  if (allowed === null) return <PageSkeleton />;

  const s = summary.data;
  const signals: Signal[] = [
    figure("servers", "Servers", s?.servers, summary.failed),
    figure(
      "members",
      s && s.members !== null && s.members_known_for !== null && s.servers !== null &&
        s.members_known_for < s.servers
        ? `Members, in ${formatCount(s.members_known_for)} of ${formatCount(s.servers)} servers`
        : "Members",
      s?.members,
      summary.failed,
    ),
  ];
  if (holdsStats) {
    signals.push(figure("uses", "Interactions and events in the last 30 days", usage30.data?.total, usage30.failed));
  }

  // Only sections this person holds ever load: an unheld section keeps its
  // starting `loading: true` forever, so it must not count here or Refresh would
  // stay disabled for anyone without stats.
  const anyLoading =
    summary.loading ||
    (holdsStats && (servers.loading || usage.loading || usage30.loading));

  return (
    <div className="page">
      <DashHero
        className="staff-hero"
        eyebrow="Staff"
        title="Stygian Relay"
        sub={heroSentence(holdsStats)}
        actions={
          <div className="staff-hero__act">
            <button
              type="button"
              className="btn btn-secondary"
              disabled={anyLoading}
              onClick={refresh}
            >
              {anyLoading ? "Loading..." : "Refresh"}
            </button>
          </div>
        }
      />

      <div className="ov-command">
        <SignalStrip signals={signals} />
      </div>

      <div className="ov-grid">
        {/* Hidden while this staff member holds no responsibilities (stats only):
            an always-empty "Needs attention" would read as an all-clear for work
            they do not do. */}
        {s && s.items.length > 0 && (
          <NeedsAttention items={s.items} failed={false} />
        )}

        {holdsStats && (
          <StaffServerList
            data={servers.data}
            loading={servers.loading}
            failed={servers.failed}
            selectedId={selected?.id ?? null}
            selectedFeature={selectedFeature}
            onSelectFeature={setSelectedFeature}
            onSelect={(server: StaffServer | null) =>
              pickServer(server ? { id: server.guild_id, name: serverLabel(server.name, server.guild_id) } : null)
            }
          />
        )}

        {holdsStats && (
          <UsagePanel
            ref={usageRef}
            days={days}
            onDays={setDays}
            server={selected}
            onClearServer={() => setSelected(null)}
            onPickServer={pickServer}
            feature={selectedFeature}
            onPickFeature={setSelectedFeature}
            data={usage.data}
            loading={usage.loading}
            failed={usage.failed}
          />
        )}
      </div>
    </div>
  );
}

export default StaffPage;
