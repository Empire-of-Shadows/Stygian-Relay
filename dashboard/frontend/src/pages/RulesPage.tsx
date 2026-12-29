import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import type { Channel, GuildOverview, Rule } from "../api/types";
import { formatError } from "../_engine/api/formatError";
import { Alert } from "../_engine/components/Alert";
import { DashHero } from "../_engine/components/DashHero";
import { useGuilds } from "../_engine/components/overview/GuildContext";
import ConfirmDialog from "../components/ConfirmDialog";
import { AdminNav, useAdminHref } from "../components/AdminNav";
import SignalStrip, { type Signal } from "../_engine/components/overview/SignalStrip";
import { KeyValue, Rule as Divider, Tile } from "../_engine/components/overview/Tile";
import { formatCount, formatDate, formatRelative } from "../_engine/format";
import { asPermissionDetail } from "../_engine/api/permissions";
import type { PermissionDetail, PermissionIncidentsResponse } from "../_engine/api/permissions";
import { usePermissionIncidents } from "../_engine/components/permissions/PermissionIncidents";
import { PermissionProblem } from "../_engine/components/permissions/PermissionProblem";
import type { ChannelNames } from "../_engine/components/permissions/PermissionProblem";
import { RuleFailures } from "../components/rules/RuleFailures";
import { activeRulesText } from "../components/overview/format";

/*
 * Forwarding rules.
 *
 * This replaced a five-column table of raw snowflakes with Edit / Pause / Delete
 * buttons and a browser confirm() on the delete. The table said nothing about whether a
 * rule was doing anything: two identical-looking rows could be one carrying a thousand
 * messages a month and one whose destination channel was deleted in March.
 *
 * A rule is a ROUTE, so it is drawn as one - the two channels it connects, whether it
 * leaves the server, how much it carried, and a live dot. The figures come from the
 * overview endpoint, which already computes per-rule 30-day counts for the home page;
 * the rules list itself carries no counts.
 *
 * Every count here is real or absent. A rule the overview has no figure for renders
 * "not counted" rather than a zero that would read as "carried nothing".
 */

/** A rule that was just switched on, and what it still lacks. The editor hands one over in
 *  the navigation state when its save resumed the rule. */
export interface ResumedRule {
  guildId: string;
  ruleId: string;
  name: string;
  detail: PermissionDetail;
}

export function RulesPage() {
  const { guildId } = useParams<{ guildId: string }>();
  const { guilds } = useGuilds();
  const guildName = guilds.find((g) => g.id === guildId)?.name ?? "Server";
  const adminHref = useAdminHref();
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [overview, setOverview] = useState<GuildOverview | null>(null);
  const [channels, setChannels] = useState<Map<string, string>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const [toggling, setToggling] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Rule | null>(null);
  // Rules switched on beyond what premium allows right now: the page-level notice. Each
  // rule carries its own (rule.premium_notice).
  const [premiumNotice, setPremiumNotice] = useState<string | null>(null);
  // What Discord refused the bot for a rule, shown on that rule's card.
  const [incidents, setIncidents, refreshIncidents] = usePermissionIncidents(guildId ?? "");
  const location = useLocation();
  const [resumed, setResumed] = useState<ResumedRule | null>(
    () => (location.state as { resumed?: ResumedRule } | null)?.resumed ?? null,
  );
  const navigate = useNavigate();
  useEffect(() => {
    // Read once: a reload of this page must not say it again.
    if (location.state) navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: null });
  }, [location, navigate]);
  const channelNames = useMemo(() => Object.fromEntries(channels), [channels]);

  /** Re-read the list after a pause, resume or delete: which rules are beyond the cap
   *  depends on every other rule, so one change can clear or move another's notice. */
  function refreshRules() {
    if (!guildId) return;
    api.rules(guildId)
      .then((r) => { setRules(r.rules); setPremiumNotice(r.premium_notice ?? null); })
      .catch(() => {});
  }

  useEffect(() => {
    if (!guildId) return;
    let cancelled = false;
    api.rules(guildId)
      .then((r) => {
        if (cancelled) return;
        setRules(r.rules);
        setPremiumNotice(r.premium_notice ?? null);
      })
      .catch((e) => { if (!cancelled) setError(formatError(e)); });

    // Both are enrichment. A failure leaves the rules list rendering with no figures and
    // raw ids rather than taking the page down.
    api.overview(guildId).then((o) => { if (!cancelled) setOverview(o); }).catch(() => {});
    api.channels(guildId)
      .then((list: Channel[]) => {
        if (!cancelled) setChannels(new Map(list.map((c) => [c.id, c.name])));
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [guildId]);

  /** rule_id -> messages carried in 30 days, for every rule. Absent means "no figure",
   *  not zero. (It used to be built from the overview's top six routes only, so every
   *  rule past the sixth read "not counted".) */
  const carried = useMemo(() => {
    const map = new Map<string, number>();
    for (const [ruleId, count] of Object.entries(overview?.rules?.carried_30d ?? {})) {
      map.set(ruleId, count);
    }
    return map;
  }, [overview]);

  const channelName = (id: string): string => {
    const key = String(id ?? "");
    if (!key) return "unknown channel";
    const name = channels.get(key);
    return name ? `#${name}` : `#${key}`;
  };

  async function handleToggle(rule: Rule) {
    if (!guildId || toggling) return;
    setToggling(rule.rule_id);
    setError(null);
    try {
      const res = await api.toggleRule(guildId, rule.rule_id);
      // The rule is on either way; what it still lacks is said at once.
      const detail = asPermissionDetail(res.permission_warnings);
      setResumed((prev) => {
        if (detail) return { guildId, ruleId: rule.rule_id, name: rule.rule_name, detail };
        return prev?.ruleId === rule.rule_id ? null : prev;
      });
      setRules((prev) =>
        prev?.map((r) => r.rule_id === rule.rule_id ? { ...r, is_active: res.is_active } : r) ?? null
      );
      refreshRules();
    } catch (e) {
      setError(formatError(e));
    } finally {
      setToggling(null);
    }
  }

  async function handleDelete(rule: Rule) {
    if (!guildId) return;
    setPendingDelete(null);
    setDeleting(rule.rule_id);
    setError(null);
    try {
      await api.deleteRule(guildId, rule.rule_id);
      setRules((prev) => prev?.filter((r) => r.rule_id !== rule.rule_id) ?? null);
      setResumed((prev) => (prev?.ruleId === rule.rule_id ? null : prev));
      refreshRules();
      void refreshIncidents();
    } catch (e) {
      setError(formatError(e));
    } finally {
      setDeleting(null);
    }
  }

  if (!guildId) return null;

  const total = rules?.length ?? 0;
  const active = rules?.filter((r) => r.is_active).length ?? 0;
  const paused = total - active;
  const crossServer =
    rules?.filter((r) => String(r.destination_guild_id ?? "") !== "" &&
      String(r.destination_guild_id) !== guildId).length ?? 0;
  // Only an ACTIVE rule can be idle in a way that matters - a paused rule carrying
  // nothing is doing exactly what it was told to.
  const idle = rules
    ? rules.filter((r) => r.is_active && carried.get(r.rule_id) === 0).length
    : 0;
  const maxRules = overview?.rules?.max_rules ?? null;
  const plan = overview?.plan ?? null;
  const atCap = maxRules !== null && active >= maxRules;

  const signals: Signal[] = rules === null ? [] : [
    {
      key: "active",
      value: formatCount(active),
      label: maxRules === null
        ? "Active rules"
        : overview?.rules?.in_grace && overview.rules.run_max_rules !== null
          ? `Active - up to ${overview.rules.run_max_rules} forward until premium's grace ends`
          : `Active - of ${maxRules}`,
    },
    { key: "paused", value: formatCount(paused), label: "Paused" },
    { key: "cross", value: formatCount(crossServer), label: "To another server" },
    {
      key: "idle",
      value: overview?.rules ? formatCount(idle) : "-",
      label: overview?.rules ? "Active but carried nothing" : "Idle - not counted",
    },
  ];

  return (
    <div className="page">
      <DashHero
        eyebrow={guildName}
        title="Forwarding rules"
        sub="Each rule is one route: a channel to watch, and a channel to copy into."
      />

      <AdminNav guildId={guildId} />

      <div className="ov-command">
        <Link to={adminHref(`/settings/guilds/${guildId}/rules/new`)} className="btn btn-primary">
          New rule
        </Link>
        <SignalStrip signals={signals} />
      </div>

      {error && <Alert kind="danger">{error}</Alert>}
      {premiumNotice && <Alert kind="warning">{premiumNotice}</Alert>}
      {resumed && resumed.guildId === guildId && (
        <PermissionProblem
          key={resumed.ruleId}
          detail={{ ...resumed.detail, message: `"${resumed.name}": ${resumed.detail.message}` }}
          guildId={guildId}
          load={() => api.rulePermissions(guildId, resumed.ruleId)}
          done={(r) => !asPermissionDetail(r.permission_warnings)?.grant_url}
          onValue={(r) => {
            const detail = asPermissionDetail(r.permission_warnings);
            setResumed((prev) => (prev && detail ? { ...prev, detail } : null));
          }}
          channelNames={channelNames}
        />
      )}

      {rules === null && !error && (
        <div className="ov-grid" role="status" aria-busy="true">
          <div className="skeleton-card s12" />
          <span className="visually-hidden">Loading rules</span>
        </div>
      )}

      {rules !== null && rules.length === 0 && (
        <div className="ov-grid">
          <Tile span={12} title="No rules yet" quiet>
            <p className="ov-body">
              Nothing is being forwarded in this server, because no rule tells the bot what
              to copy where. A rule takes two channels and copies every message from the
              first into the second.
            </p>
            <div className="admin-actions">
              <Link to={adminHref(`/settings/guilds/${guildId}/rules/new`)} className="btn btn-primary">
                Create your first rule
              </Link>
            </div>
          </Tile>
        </div>
      )}

      {rules !== null && rules.length > 0 && (
        <div className="ov-grid">
          <Tile
            span={8}
            title={`Your routes, ${total} rule${total === 1 ? "" : "s"}`}
            chips={
              atCap ? (
                <span className="ov-chip ov-chip--warn">Rule limit reached</span>
              ) : active > 0 ? (
                <span className="ov-chip ov-chip--good">{active} running</span>
              ) : (
                <span className="ov-chip ov-chip--warn">None active</span>
              )
            }
          >
            <div className="route-grid">
              {rules.map((rule) => (
                <RuleCard
                  key={rule.rule_id}
                  rule={rule}
                  guildId={guildId}
                  carried={carried.has(rule.rule_id) ? carried.get(rule.rule_id)! : null}
                  hasCounts={overview?.rules != null}
                  channelName={channelName}
                  busyToggle={toggling === rule.rule_id}
                  busyDelete={deleting === rule.rule_id}
                  onToggle={() => handleToggle(rule)}
                  onDelete={() => setPendingDelete(rule)}
                  incidents={incidents}
                  onIncidents={setIncidents}
                  channelNames={channelNames}
                />
              ))}
            </div>
          </Tile>

          <Tile span={4} title="What your plan allows">
            {plan ? (
              <>
                <KeyValue
                  k="Rules in use"
                  v={overview?.rules ? activeRulesText(active, overview.rules) : String(active)}
                />
                <KeyValue k="Messages per day" v={formatCount(plan.daily_limit)} />
                <KeyValue k="Plan" v={plan.is_premium ? "Premium" : "Free"} />
                <Divider />
                <p className="ov-muted">
                  {atCap
                    ? "You are at the limit. Pause a rule you are not using before adding another."
                    : "Only active rules count towards the limit. A paused rule keeps its settings."}
                </p>
                <div className="admin-actions">
                  <Link className="btn btn-secondary" to={adminHref(`/settings/guilds/${guildId}/premium`)}>
                    Plan details
                  </Link>
                </div>
              </>
            ) : (
              <p className="ov-muted">
                Your plan's limits could not be loaded right now. Refresh to try again.
              </p>
            )}
          </Tile>
        </div>
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        title={`Delete "${pendingDelete?.rule_name ?? ""}"?`}
        message={
          "This removes the rule for good. Messages it has already forwarded stay where " +
          "they are - deleting the rule only stops it copying anything from now on. If you " +
          "only want to stop it for a while, pause it instead."
        }
        confirmLabel="Delete rule"
        destructive
        onConfirm={() => pendingDelete && handleDelete(pendingDelete)}
        onCancel={() => setPendingDelete(null)}
      />
    </div>
  );
}

/**
 * One rule as a route card.
 *
 * Adapted from the analytics page's RouteCards, which had no way to act on a rule and no
 * idea when one was created. The share bar at the foot of the analytics version is
 * dropped here: a rule's share of total traffic is an analytics question, and this page
 * is about the setup.
 */
function RuleCard({
  rule,
  guildId,
  carried,
  hasCounts,
  channelName,
  busyToggle,
  busyDelete,
  onToggle,
  onDelete,
  incidents,
  onIncidents,
  channelNames,
}: {
  rule: Rule;
  guildId: string;
  /** Null when the overview could not be loaded - NOT the same as zero. */
  carried: number | null;
  hasCounts: boolean;
  channelName: (id: string) => string;
  busyToggle: boolean;
  busyDelete: boolean;
  onToggle: () => void;
  onDelete: () => void;
  /** Every open failure of the server; the card shows its own rule's. */
  incidents: PermissionIncidentsResponse | null;
  onIncidents: (next: PermissionIncidentsResponse | null) => void;
  channelNames: ChannelNames;
}) {
  const adminHref = useAdminHref();
  const crossServer =
    String(rule.destination_guild_id ?? "") !== "" &&
    String(rule.destination_guild_id) !== guildId;

  return (
    <div
      className={`route-card${rule.is_active ? "" : " route-card--muted"}`}
      style={{ "--share": "0%" } as CSSProperties}
    >
      <div className="route-card__top">
        <span className="route-name" title={rule.rule_name}>
          {rule.rule_name}
        </span>
        <span
          className={`route-status route-status--${rule.is_active ? "active" : "paused"}`}
          title={rule.is_active ? "Active" : "Paused"}
          aria-label={rule.is_active ? "Active" : "Paused"}
        />
      </div>

      <div className="route-path">
        <span className="chan-chip" title={channelName(rule.source_channel_id)}>
          {channelName(rule.source_channel_id)}
        </span>
        <span className="route-arrow" aria-hidden="true">-&gt;</span>
        <span className="chan-chip" title={channelName(rule.destination_channel_id)}>
          {crossServer ? "a channel elsewhere" : channelName(rule.destination_channel_id)}
        </span>
        {crossServer && (
          <span className="route-xguild" title="Copies into another server">
            another server
          </span>
        )}
      </div>

      <div>
        <KeyValue
          k="Carried, 30 days"
          v={
            hasCounts
              ? carried === null
                ? "not counted"
                : `${formatCount(carried)} message${carried === 1 ? "" : "s"}`
              : "not counted"
          }
        />
        <KeyValue
          k="Created"
          v={rule.created_at ? formatDate(rule.created_at) : "unknown"}
        />
        <KeyValue
          k="Last edited"
          v={rule.updated_at ? formatRelative(rule.updated_at) : "never"}
        />
      </div>

      {/* Still shown as active: nothing is switched off for premium. This says why it is
          not forwarding, or when it stops in the grace period after premium ended. */}
      {rule.is_active && rule.premium_notice && (
        <p className="ov-muted" role="note">
          <span className="ov-chip ov-chip--warn">Premium</span> {rule.premium_notice}
        </p>
      )}

      <RuleFailures
        guildId={guildId}
        ruleId={rule.rule_id}
        incidents={incidents}
        onIncidents={onIncidents}
        channelNames={channelNames}
      />

      <div className="admin-actions" style={{ marginTop: "auto" }}>
        <Link
          to={adminHref(`/settings/guilds/${guildId}/rules/${rule.rule_id}`)}
          className="btn btn-secondary small"
        >
          Edit
        </Link>
        <button
          type="button"
          className={`btn small ${rule.is_active ? "ghost" : "btn-success"}`}
          onClick={onToggle}
          disabled={busyToggle}
        >
          {busyToggle ? "Working..." : rule.is_active ? "Pause" : "Resume"}
        </button>
        <button
          type="button"
          className="btn btn-danger small"
          onClick={onDelete}
          disabled={busyDelete}
        >
          {busyDelete ? "Deleting..." : "Delete"}
        </button>
      </div>
    </div>
  );
}
