import { forwardRef } from "react";
import type { StaffUsage, UsageFeature, UsageWindowDays } from "../../api/types";
import AreaChart from "../../_engine/components/charts/AreaChart";
import { formatCount, formatDayLabel } from "../../_engine/format";
import { Rule, SectionUnavailable, Stat } from "../../_engine/components/overview/Tile";
import { featureLabel } from "./featureLabels";

/*
 * How often each feature is used, for staff holding `relay.stats`: a 7, 30 or
 * 90 day window, a daily chart, and the commands and the buttons ranked by use
 * with how many servers used each. Everywhere, or in one server picked from the
 * server list. Counts only: the bot records no member with any of them.
 */

export const USAGE_WINDOWS: UsageWindowDays[] = [7, 30, 90];

interface UsagePanelProps {
  days: UsageWindowDays;
  onDays: (days: UsageWindowDays) => void;
  /** The one server the figures are narrowed to, or null for every server. */
  server: { id: string; name: string } | null;
  onClearServer: () => void;
  /** Narrow to a server from the "most active servers" list. */
  onPickServer: (server: { id: string; name: string }) => void;
  data: StaffUsage | null;
  loading: boolean;
  failed: boolean;
}

function RankedFeatures({
  title,
  features,
  showServers,
  empty,
}: {
  title: string;
  features: UsageFeature[];
  showServers: boolean;
  empty: string;
}) {
  const peak = features.reduce((max, f) => Math.max(max, f.count), 0);
  return (
    <div className="staff-rank">
      <h3 className="staff-rank__title">{title}</h3>
      {features.length === 0 ? (
        <p className="ov-muted">{empty}</p>
      ) : (
        <ol className="staff-rank__list">
          {features.map((f) => (
            <li className="staff-rank__row" key={f.name}>
              <span className="staff-rank__name" title={f.name}>
                {featureLabel(f.name)}
              </span>
              <span className="staff-rank__count">{formatCount(f.count)}</span>
              <span className="ov-meter staff-rank__meter" aria-hidden="true">
                <span
                  className="ov-meter__fill"
                  style={{ display: "block", width: `${peak ? (f.count / peak) * 100 : 0}%` }}
                />
              </span>
              {showServers && (
                <span className="staff-rank__servers">
                  used in {formatCount(f.servers)} {f.servers === 1 ? "server" : "servers"}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

const UsagePanel = forwardRef<HTMLElement, UsagePanelProps>(function UsagePanel(
  { days, onDays, server, onClearServer, onPickServer, data, loading, failed },
  ref,
) {
  const where = server ? `in ${server.name}` : "across every server";

  let body;
  if (failed && !data) {
    body = <SectionUnavailable what="The usage figures" />;
  } else if (!data) {
    body = (
      <div className="skeleton-card" role="status" aria-busy="true">
        <span className="visually-hidden">Loading usage...</span>
      </div>
    );
  } else if (data.total === null) {
    body = (
      <p className="ov-body">
        Not known yet. The bot has not recorded any use of its commands or buttons; counting starts
        once the updated bot is running.
      </p>
    );
  } else {
    const points = data.daily.map((d) => ({ label: formatDayLabel(d.date), value: d.total }));
    body = (
      <>
        <Stat value={formatCount(data.total)} label={`Uses in the last ${data.days} days`} />
        {data.total === 0 ? (
          <p className="ov-muted">No command or button was used {where} in this window.</p>
        ) : (
          <AreaChart
            points={points}
            ariaLabel={`Uses of Stygian Relay's commands and buttons per day ${where}, over the last ${data.days} days`}
            unit="uses"
          />
        )}
        <Rule />
        <div className="staff-rank-cols">
          <RankedFeatures
            title="Commands"
            features={data.commands}
            showServers={!server}
            empty="No command was used in this window."
          />
          <RankedFeatures
            title="Buttons and menus"
            features={data.components}
            showServers={!server}
            empty="No button or menu was used in this window."
          />
        </div>
        {!server && data.top_servers.length > 0 && (
          <>
            <Rule />
            <div className="staff-rank">
              <h3 className="staff-rank__title">Most active servers</h3>
              <ol className="staff-rank__list">
                {data.top_servers.map((s) => {
                  const name = s.name ?? `Server ${s.guild_id}`;
                  return (
                    <li className="staff-rank__row" key={s.guild_id}>
                      <button
                        type="button"
                        className="ov-link staff-rank__name"
                        onClick={() => onPickServer({ id: s.guild_id, name })}
                      >
                        {name}
                      </button>
                      <span className="staff-rank__count">{formatCount(s.total)}</span>
                    </li>
                  );
                })}
              </ol>
            </div>
          </>
        )}
      </>
    );
  }

  return (
    <section ref={ref} className="ov-card s12 staff-usage" aria-labelledby="staff-usage-title" tabIndex={-1}>
      <div className="ov-card__head">
        <span className="ov-card__title" id="staff-usage-title">
          Usage
        </span>
        {server && (
          <span className="ov-chip ov-chip--live staff-usage__scope">
            Only {server.name}
            <button
              type="button"
              className="staff-usage__clear"
              aria-label={`Show every server instead of only ${server.name}`}
              onClick={onClearServer}
            >
              Every server
            </button>
          </span>
        )}
        <div className="ov-card__act">
          {loading && data && <span className="ov-muted" role="status">Refreshing...</span>}
          <div className="ov-chiprow" role="group" aria-label="Time window">
            {USAGE_WINDOWS.map((d) => (
              <button
                key={d}
                type="button"
                className="ov-chip"
                aria-pressed={d === days}
                onClick={() => onDays(d)}
              >
                {d} days
              </button>
            ))}
          </div>
        </div>
      </div>
      {body}
      <p className="ov-muted">
        Counted per server per day, without recording who used anything. Up to a minute old.
      </p>
    </section>
  );
});

export default UsagePanel;
