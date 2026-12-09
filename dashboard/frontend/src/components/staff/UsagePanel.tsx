import { forwardRef } from "react";
import type { FeatureUsage, StaffUsage, UsageFeature, UsageWindowDays } from "../../api/types";
import AreaChart from "../../_engine/components/charts/AreaChart";
import { formatCount, formatDayLabel } from "../../_engine/format";
import { Rule, SectionUnavailable, Stat } from "../../_engine/components/overview/Tile";
import { featureGroupLabel, featureLabel, featureMetricLabel } from "./featureLabels";

export const USAGE_WINDOWS: UsageWindowDays[] = [7, 30, 90];

interface UsagePanelProps {
  days: UsageWindowDays;
  onDays: (days: UsageWindowDays) => void;
  server: { id: string; name: string } | null;
  onClearServer: () => void;
  onPickServer: (server: { id: string; name: string }) => void;
  feature: string | null;
  onPickFeature: (feature: string | null) => void;
  data: StaffUsage | null;
  loading: boolean;
  failed: boolean;
}

function FeatureBreakdown({
  features,
  selectedFeature,
  onSelectFeature,
  showServers,
  activeServerCount,
}: {
  features: FeatureUsage[];
  selectedFeature: string | null;
  onSelectFeature: (feature: string | null) => void;
  showServers: boolean;
  activeServerCount: number | null;
}) {
  const peak = features.reduce((max, f) => Math.max(max, f.total), 0);
  return (
    <div className="staff-rank">
      <h3 className="staff-rank__title">Features</h3>
      {features.length === 0 ? (
        <p className="ov-muted">No feature activity recorded in this window.</p>
      ) : (
        <div className="staff-feature-grid">
          {features.map((f) => {
            const active = f.key === selectedFeature;
            const adoption =
              showServers && activeServerCount && activeServerCount > 0
                ? `used in ${formatCount(f.servers)} of ${formatCount(activeServerCount)} servers`
                : showServers
                  ? `used in ${formatCount(f.servers)} ${f.servers === 1 ? "server" : "servers"}`
                  : null;
            return (
              <div
                key={f.key}
                className={
                  active ? "staff-feature-card staff-feature-card--active" : "staff-feature-card"
                }
              >
                <div className="staff-feature-card__head">
                  <button
                    type="button"
                    className="staff-feature-card__btn"
                    aria-pressed={active}
                    onClick={() => onSelectFeature(active ? null : f.key)}
                  >
                    {featureGroupLabel(f.key)}
                  </button>
                  <span className="staff-feature-card__total">{formatCount(f.total)}</span>
                </div>
                <span className="ov-meter staff-rank__meter" aria-hidden="true">
                  <span
                    className="ov-meter__fill"
                    style={{ display: "block", width: `${peak ? (f.total / peak) * 100 : 0}%` }}
                  />
                </span>
                {adoption && <span className="staff-feature-card__meta">{adoption}</span>}
                {f.metrics.length > 0 && (
                  <ul className="staff-feature-metrics">
                    {f.metrics.map((m) => (
                      <li key={m.name} className="staff-feature-metrics__row">
                        <span>{featureMetricLabel(m.name)}</span>
                        <span className="staff-feature-metrics__count">
                          {formatCount(m.count)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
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
  {
    days,
    onDays,
    server,
    onClearServer,
    onPickServer,
    feature,
    onPickFeature,
    data,
    loading,
    failed,
  },
  ref,
) {
  const where = server ? `in ${server.name}` : "across every server";
  const what = feature ? `${featureGroupLabel(feature)} uses` : "Interactions and events";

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
        Not known yet. The bot has not recorded any feature, command, or button activity yet;
        counting starts once the updated bot is running.
      </p>
    );
  } else {
    const points = data.daily.map((d) => ({ label: formatDayLabel(d.date), value: d.total }));
    const featureRows = data.features ?? [];
    body = (
      <>
        <Stat value={formatCount(data.total)} label={`${what} in the last ${data.days} days`} />
        {!feature && (
          <p className="ov-muted">
            Figures before 9 December 2026 count interactions only, so the chart steps up from
            that date.
          </p>
        )}
        {data.total === 0 ? (
          <p className="ov-muted">
            No {feature ? `${featureGroupLabel(feature)} ` : ""}activity was recorded {where} in
            this window.
          </p>
        ) : (
          <AreaChart
            points={points}
            ariaLabel={`${what} per day ${where}, over the last ${data.days} days`}
            unit={feature ? "uses" : "interactions and events"}
          />
        )}
        <Rule />
        <FeatureBreakdown
          features={featureRows}
          selectedFeature={feature}
          onSelectFeature={onPickFeature}
          showServers={!server}
          activeServerCount={data.active_server_count ?? null}
        />
        {!server && data.top_servers.length > 0 && (
          <>
            <Rule />
            <div className="staff-rank">
              <h3 className="staff-rank__title">
                {feature
                  ? `Most active servers - ${featureGroupLabel(feature)}`
                  : "Most active servers"}
              </h3>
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
        {(data.commands.length > 0 || data.components.length > 0) && (
          <details className="staff-raw-details">
            <summary className="staff-raw-details__summary">
              Raw commands and buttons ({formatCount(data.commands.length)} commands,{" "}
              {formatCount(data.components.length)} buttons)
            </summary>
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
          </details>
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
        {feature && (
          <span className="ov-chip ov-chip--live staff-usage__scope">
            Only {featureGroupLabel(feature)}
            <button
              type="button"
              className="staff-usage__clear"
              aria-label={`Show all features instead of only ${featureGroupLabel(feature)}`}
              onClick={() => onPickFeature(null)}
            >
              All features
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
