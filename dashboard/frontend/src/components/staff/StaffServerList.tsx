import { useId, useMemo, useState } from "react";
import type { StaffServer, StaffServerList as StaffServerListData } from "../../api/types";
import { formatCount, formatDate } from "../../_engine/format";
import { SectionUnavailable, Tile } from "../../_engine/components/overview/Tile";
import { featureGroupLabel } from "./featureLabels";
import ServerIcon, { serverLabel } from "./ServerIcon";

type SortKey = "usage" | "name" | "members";

const SORTS: { key: SortKey; label: string }[] = [
  { key: "usage", label: "Most used" },
  { key: "name", label: "Name" },
  { key: "members", label: "Most members" },
];

function known(n: number | null): number {
  return n === null ? -1 : n;
}

function byName(a: StaffServer, b: StaffServer): number {
  return serverLabel(a.name, a.guild_id).localeCompare(serverLabel(b.name, b.guild_id), undefined, {
    sensitivity: "base",
  });
}

function sortServers(servers: StaffServer[], key: SortKey): StaffServer[] {
  const out = [...servers];
  out.sort((a, b) => {
    if (key === "name") return byName(a, b);
    const pick =
      key === "usage"
        ? (s: StaffServer) => known(s.usage_30d)
        : (s: StaffServer) => known(s.member_count);
    return pick(b) - pick(a) || byName(a, b);
  });
  return out;
}

function Figure({ value }: { value: number | null }) {
  if (value === null) return <span className="staff-unknown">not known yet</span>;
  return <>{formatCount(value)}</>;
}

interface StaffServerListProps {
  data: StaffServerListData | null;
  loading: boolean;
  failed: boolean;
  selectedId: string | null;
  selectedFeature: string | null;
  onSelectFeature: (feature: string | null) => void;
  onSelect: (server: StaffServer | null) => void;
}

export default function StaffServerList({
  data,
  loading,
  failed,
  selectedId,
  selectedFeature,
  onSelectFeature,
  onSelect,
}: StaffServerListProps) {
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortKey>("usage");
  const searchId = useId();
  const sortId = useId();
  const featureId = useId();

  const availableFeatures = data?.available_features ?? [];

  const rows = useMemo(() => {
    const servers = data?.servers ?? [];
    const q = query.trim().toLowerCase();
    let filtered = q
      ? servers.filter(
          (s) => (s.name ?? "").toLowerCase().includes(q) || s.guild_id.includes(q),
        )
      : servers;
    if (selectedFeature) {
      filtered = filtered.filter((s) => (s.features_30d?.[selectedFeature] ?? 0) > 0);
    }
    return sortServers(filtered, sort);
  }, [data, query, sort, selectedFeature]);

  const total = data?.servers.length ?? 0;

  return (
    <Tile
      span={12}
      title="Servers"
      chips={
        data && data.left_count !== null ? (
          <span className="ov-chip">
            {formatCount(total)} {total === 1 ? "server" : "servers"}
          </span>
        ) : null
      }
    >
      {failed && !data ? (
        <SectionUnavailable what="The server list" />
      ) : !data ? (
        <div className="skeleton-card" role="status" aria-busy="true">
          <span className="visually-hidden">Loading servers...</span>
        </div>
      ) : data.left_count === null ? (
        <p className="ov-body">
          Not known yet. The bot fills this list in as it starts up, so it appears shortly after
          the bot is updated.
        </p>
      ) : total === 0 ? (
        <p className="ov-body">Stygian-Relay is not in any server right now.</p>
      ) : (
        <>
          <div className="staff-tools">
            <label className="visually-hidden" htmlFor={searchId}>
              Search servers by name or id
            </label>
            <input
              id={searchId}
              type="search"
              className="staff-input"
              placeholder="Search servers"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {availableFeatures.length > 0 && (
              <span className="staff-tools__sort">
                <label className="staff-tools__label" htmlFor={featureId}>
                  Feature
                </label>
                <select
                  id={featureId}
                  className="staff-input staff-input--select"
                  value={selectedFeature ?? ""}
                  onChange={(e) => onSelectFeature(e.target.value || null)}
                >
                  <option value="">All features</option>
                  {availableFeatures.map((key) => (
                    <option key={key} value={key}>
                      {featureGroupLabel(key)}
                    </option>
                  ))}
                </select>
              </span>
            )}
            <span className="staff-tools__sort">
              <label className="staff-tools__label" htmlFor={sortId}>
                Sort
              </label>
              <select
                id={sortId}
                className="staff-input staff-input--select"
                value={sort}
                onChange={(e) => setSort(e.target.value as SortKey)}
              >
                {SORTS.map((s) => (
                  <option key={s.key} value={s.key}>
                    {s.label}
                  </option>
                ))}
              </select>
            </span>
            {loading && <span className="ov-muted" role="status">Refreshing...</span>}
          </div>

          {rows.length === 0 ? (
            <p className="ov-muted" role="status">
              {selectedFeature && !query.trim()
                ? `No server used ${featureGroupLabel(selectedFeature)} in the last 30 days.`
                : `No server matches "${query.trim()}".`}
            </p>
          ) : (
            <div className="staff-table-wrap">
              <table className="staff-table">
                <caption className="visually-hidden">
                  Servers Stygian-Relay is in. Pick one to show only its usage.
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Server</th>
                    <th scope="col">Features, 30 days</th>
                    <th scope="col" className="num">Members</th>
                    <th scope="col" className="num">Interactions and events, 30 days</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((server) => {
                    const name = serverLabel(server.name, server.guild_id);
                    const selected = server.guild_id === selectedId;
                    const activeFeats = Object.entries(server.features_30d ?? {})
                      .filter(([, count]) => count > 0)
                      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
                    return (
                      <tr key={server.guild_id} className={selected ? "is-selected" : undefined}>
                        <th scope="row">
                          <button
                            type="button"
                            className="staff-server"
                            aria-pressed={selected}
                            title={
                              server.first_seen_at
                                ? `Added ${formatDate(server.first_seen_at)}`
                                : undefined
                            }
                            onClick={() => onSelect(selected ? null : server)}
                          >
                            <ServerIcon url={server.icon_url} name={name} />
                            <span className="staff-server__name">{name}</span>
                          </button>
                        </th>
                        <td data-label="Features, 30 days">
                          {activeFeats.length === 0 ? (
                            <span className="staff-unknown">none yet</span>
                          ) : (
                            <div className="staff-badges">
                              {activeFeats.map(([key, count]) => (
                                <span
                                  key={key}
                                  className={
                                    key === selectedFeature
                                      ? "staff-badge staff-badge--active"
                                      : "staff-badge"
                                  }
                                  title={`${featureGroupLabel(key)}: ${formatCount(count)} uses`}
                                >
                                  {featureGroupLabel(key)}
                                </span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td className="num" data-label="Members">
                          <Figure value={server.member_count} />
                        </td>
                        <td className="num" data-label="Interactions and events, 30 days">
                          <Figure value={server.usage_30d} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          <p className="ov-muted">
            {rows.length < total
              ? `Showing ${formatCount(rows.length)} of ${formatCount(total)} servers. `
              : ""}
            {data.left_count > 0
              ? `${formatCount(data.left_count)} ${data.left_count === 1 ? "server" : "servers"} the bot has left ${data.left_count === 1 ? "is" : "are"} not listed. `
              : ""}
            Pick a server to show only its usage.
          </p>
        </>
      )}
    </Tile>
  );
}
