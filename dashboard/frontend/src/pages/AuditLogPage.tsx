import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { AuditLogEntry } from "../api/types";
import { formatError } from "../_engine/api/formatError";
import { Alert } from "../_engine/components/Alert";
import { DashHero } from "../_engine/components/DashHero";
import { useGuilds } from "../_engine/components/overview/GuildContext";
import { KeyValue, Rule as Divider, Tile } from "../_engine/components/overview/Tile";
import { formatDateTime, formatRelative } from "../_engine/format";
import { AdminNav } from "../components/AdminNav";

/*
 * The change history.
 *
 * It used to be a five-column table where the "Actor" column was a raw snowflake and the
 * "Details" column was the first 120 characters of JSON. Nobody can read that, and the
 * one question the page exists to answer - who changed what, and when - was the one thing
 * it did not say.
 *
 * Every known action is written as a sentence. An action with no sentence yet falls back
 * to its raw name rather than being hidden, so a new bot-side or dashboard-side action
 * appears here the day it ships instead of silently vanishing.
 *
 * The name comes from `payload.actor_name`, which the dashboard's own writer records
 * alongside the id. Older entries and the bot's own writer carry only the id, so the id
 * is what renders then - never a fabricated name.
 */

// Only categories a writer actually produces (verified 2026-08-24: the audit
// writers emit exactly rules/settings/premium - the old "guild" and "system"
// options always returned an empty page).
const CATEGORIES = ["", "rules", "settings", "premium"];

const CATEGORY_LABELS: Record<string, string> = {
  rules: "Forwarding rules",
  settings: "Server settings",
  premium: "Premium",
};

function categoryLabel(category: string): string {
  return CATEGORY_LABELS[category] ?? category ?? "Other";
}

/**
 * One entry as a sentence.
 *
 * `payload` is typed loosely because two writers fill it - the bot's AuditLog and the
 * dashboard's - so every read is defensive. A missing field degrades the sentence rather
 * than throwing.
 */
function describe(entry: AuditLogEntry): string {
  const p = entry.payload ?? {};
  const str = (key: string): string => {
    const value = p[key];
    return typeof value === "string" || typeof value === "number" ? String(value) : "";
  };
  const ruleName = str("rule_name") || str("rule_id") || "a rule";
  const fields = Array.isArray(p.fields) ? (p.fields as unknown[]).map(String) : [];

  switch (entry.action) {
    case "create_rule":
      return `Created the forwarding rule "${ruleName}".`;
    case "update_rule":
      return fields.length > 0
        ? `Edited the forwarding rule "${ruleName}" (${fields.length} setting${fields.length === 1 ? "" : "s"} changed).`
        : `Edited the forwarding rule "${ruleName}".`;
    case "delete_rule":
      return `Deleted the forwarding rule "${ruleName}".`;
    case "pause_rule":
      return `Paused the forwarding rule "${ruleName}".`;
    case "resume_rule":
      return `Resumed the forwarding rule "${ruleName}".`;
    case "update_config":
      return fields.length > 0
        ? `Changed the server settings (${humanFields(fields)}).`
        : "Changed the server settings.";
    case "create_role":
      return `Created the role "${str("name")}".`;
    case "create_channel":
      return `Created the channel #${str("name")}.`;
    case "set_manager_role":
      return "Changed which role can manage the relay.";
    case "remove_manager_role":
      return "Removed the Manager Role.";
    case "set_log_channel":
      return "Changed the log channel.";
    case "remove_log_channel":
      return "Cleared the log channel.";
    case "set_inbound_allowed":
      return "Changed the cross-server allowlist.";
    case "clear_inbound_allowed":
      return "Cleared the cross-server allowlist.";
    case "toggle_forwarding_enabled":
      return `Turned forwarding ${p.new_value ? "on" : "off"}.`;
    case "toggle_notify_on_error":
      return `Turned the daily limit notice ${p.new_value ? "on" : "off"}.`;
    case "auto_clear_manager_role":
      return "The Manager Role was deleted in Discord, so it was cleared.";
    case "auto_clear_log_channel":
      return "The log channel was deleted in Discord, so it was cleared.";
    case "auto_deactivate_rule":
      return str("reason")
        ? `Paused the forwarding rule "${ruleName}" automatically (${str("reason")}).`
        : `Paused the forwarding rule "${ruleName}" automatically.`;
    case "grant": {
      const days = str("days");
      return days ? `Granted premium for ${days} days.` : "Granted premium with no end date.";
    }
    case "revoke":
      return "Removed the manually granted premium.";
    case "premium_lapse_grace": {
      const ends = Number(p.grace_ends_at);
      const known = Number.isFinite(ends) && ends > 0;
      const when = known ? ` until ${new Date(ends * 1000).toLocaleString()}` : "";
      const graceOver = known && ends * 1000 <= Date.now();
      const verb = graceOver ? "kept" : "keep";
      // Where the "Premium has ended" log-channel notice went (written by the bot). Once
      // the grace is over a notice still owed ("due", or "not_sent": the lapse was first
      // seen after it) is never posted. "sending" means the bot stopped mid-send, so the
      // notice may or may not have gone out.
      const notice = str("notice");
      const posted = notice === "nowhere"
        ? " No notice was posted: no log channel is set, or the bot cannot post in it."
        : notice === "gave_up"
          ? " The notice could not be posted in the log channel (Discord kept failing)."
          : graceOver && (notice === "due" || notice === "not_sent")
            ? " No notice was posted."
            : graceOver && notice === "sending"
              ? " The notice may not have been posted."
              : "";
      return `Premium ended. Premium features ${verb} working${when}, then the free limits apply until premium is renewed. Nothing was deleted or changed.${posted}`;
    }
    default: {
      // The Discord panel's own entries: "<action>:<section>.<setting>".
      const panel = /^(\w+):([\w-]+)\.([\w-]+)$/.exec(entry.action);
      if (panel) return describePanel(panel[1], panel[2], panel[3], p);
      // Unknown action: say what the raw name was rather than inventing a sentence, so a
      // new action is visible here the day it ships.
      return entry.action ? entry.action.replace(/_/g, " ") : "Made a change.";
    }
  }
}

/** A change made in the Discord admin panel, as a sentence. */
function describePanel(
  action: string,
  section: string,
  key: string,
  p: Record<string, unknown>,
): string {
  const cleared = action === "clear";
  if (action === "create" && (key === "manager_role" || key === "log_channel")) {
    return key === "manager_role"
      ? "Created a new role in the Discord panel and made it the Manager Role."
      : "Created a new channel in the Discord panel and made it the log channel.";
  }
  // Older entries name the list's previous key (manage_rules); the section is stable.
  if (section === "forwarding_rules") {
    if (action !== "delete") return "Changed the forwarding rules in the Discord panel.";
    // Entries before 2026-12-30 hold the deleted rule's id only, as plain text.
    const name = (p.old_value as { rule_name?: unknown } | null | undefined)?.rule_name;
    return typeof name === "string" && name
      ? `Deleted the forwarding rule "${name}" in the Discord panel.`
      : "Deleted a forwarding rule in the Discord panel.";
  }
  switch (key) {
    case "manager_role":
      return cleared ? "Removed the Manager Role." : "Changed which role can manage the relay.";
    case "log_channel":
      return cleared ? "Cleared the log channel." : "Changed the log channel.";
    case "inbound_allowlist":
      return cleared ? "Cleared the cross-server allowlist." : "Changed the cross-server allowlist.";
    case "forwarding":
      return `Turned forwarding ${p.new_value ? "on" : "off"} in the Discord panel.`;
    case "notify_on_error":
      return `Turned the daily limit notice ${p.new_value ? "on" : "off"} in the Discord panel.`;
    case "delete_server_data":
      // A run that could not delete everything is recorded with other words.
      return String(p.new_value ?? "").startsWith("all server data deleted")
        ? "Deleted this server's stored data and reset every setting."
        : "Tried to delete this server's stored data, but some of it could not be deleted.";
    case "holiday_art":
      return `Turned holiday artwork ${p.new_value ? "on" : "off"} in the Discord panel.`;
    default:
      return `Changed ${key.replace(/_/g, " ")} in the Discord panel.`;
  }
}

/** Turn stored field paths into something readable in a sentence. */
function humanFields(fields: string[]): string {
  const NAMES: Record<string, string> = {
    is_enabled: "the master switch",
    "features.forwarding_enabled": "the master switch",
    "features.notify_on_error": "the daily limit notice",
    "features.holiday_art_enabled": "holiday artwork",
    master_log_channel_id: "the log channel",
    manager_role_id: "who can manage",
    inbound_allowed_guilds: "the cross-server allowlist",
  };
  const named = Array.from(new Set(fields.map((f) => NAMES[f] ?? f)));
  if (named.length === 1) return named[0];
  if (named.length === 2) return `${named[0]} and ${named[1]}`;
  return `${named.slice(0, -1).join(", ")} and ${named[named.length - 1]}`;
}

function actorLabel(entry: AuditLogEntry): string {
  const name = entry.payload?.actor_name;
  if (typeof name === "string" && name.trim()) return name;
  // The bot's own events, and the panel's older duplicate entries, carry a word, not an id.
  if (entry.actor_id === "system") return "Stygian Relay";
  if (entry.actor_id === "panel") return "Discord panel";
  return entry.actor_id || "unknown";
}

export function AuditLogPage() {
  const { guildId } = useParams<{ guildId: string }>();
  const { guilds } = useGuilds();
  const guildName = guilds.find((g) => g.id === guildId)?.name ?? "Server";
  const [searchParams, setSearchParams] = useSearchParams();

  const category = searchParams.get("category") ?? "";
  const actorFilter = searchParams.get("actor") ?? "";

  const [entries, setEntries] = useState<AuditLogEntry[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const setParam = (key: string, value: string) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  };

  const load = useCallback(
    async (before?: string) => {
      if (!guildId) return;
      setLoading(true);
      setError(null);
      try {
        const res = await api.auditLog(guildId, before ?? null, category || null, 50);
        setEntries((prev) => (before ? [...prev, ...res.entries] : res.entries));
        setCursor(res.next_cursor);
        setHasMore(res.next_cursor !== null);
      } catch (e) {
        setError(formatError(e));
      } finally {
        setLoading(false);
      }
    },
    [guildId, category],
  );

  useEffect(() => {
    setEntries([]);
    setCursor(null);
    load();
  }, [load]);

  /**
   * The actor filter is applied CLIENT-SIDE, over the pages already loaded.
   *
   * The API has no actor parameter, and adding one would mean a new index on a
   * TTL collection for a filter over at most a few hundred rows. The rail says how many
   * pages it is filtering so the number is never mistaken for the whole history.
   */
  const visible = useMemo(
    () => (actorFilter ? entries.filter((e) => e.actor_id === actorFilter) : entries),
    [entries, actorFilter],
  );

  const actors = useMemo(() => {
    const map = new Map<string, { id: string; label: string; count: number }>();
    for (const entry of entries) {
      const id = entry.actor_id || "unknown";
      const existing = map.get(id);
      if (existing) existing.count += 1;
      else map.set(id, { id, label: actorLabel(entry), count: 1 });
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count);
  }, [entries]);

  const byCategory = useMemo(() => {
    const map = new Map<string, number>();
    for (const entry of visible) {
      const key = entry.category || "other";
      map.set(key, (map.get(key) ?? 0) + 1);
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1]);
  }, [visible]);

  if (!guildId) return null;

  const newest = visible[0]?.created_at ?? null;

  return (
    <div className="page">
      <DashHero
        eyebrow={guildName}
        title="Change history"
        sub="Every change to this server's relay - from the dashboard and from the bot's Discord panel."
      />

      <AdminNav guildId={guildId} />

      <div className="ov-command">
        <span className="ov-muted" style={{ maxWidth: "44ch" }}>
          Every change to this server's relay - from the dashboard and from the bot's
          Discord panel. Entries are kept for a year.
        </span>
        <div className="ov-signals" style={{ gap: 12 }}>
          <div className="eos-field" style={{ marginBottom: 0 }}>
            <label htmlFor="audit-category">Area</label>
            <select
              id="audit-category"
              value={category}
              onChange={(e) => setParam("category", e.target.value)}
            >
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>{c ? categoryLabel(c) : "Everything"}</option>
              ))}
            </select>
          </div>
          <div className="eos-field" style={{ marginBottom: 0 }}>
            <label htmlFor="audit-actor">Who</label>
            <select
              id="audit-actor"
              value={actorFilter}
              onChange={(e) => setParam("actor", e.target.value)}
            >
              <option value="">Anyone</option>
              {actors.map((a) => (
                <option key={a.id} value={a.id}>{a.label}</option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {error && <Alert kind="danger">{error}</Alert>}

      <div className="ov-grid">
        <Tile
          span={8}
          title={
            visible.length === 0
              ? "Nothing recorded"
              : `${visible.length} change${visible.length === 1 ? "" : "s"} loaded`
          }
          quiet={visible.length === 0 && !loading}
        >
          {visible.length === 0 && !loading && (
            <p className="ov-body">
              {entries.length === 0
                ? "No changes have been recorded for this server yet. Anything you change here or in the bot's Discord panel will show up on this page."
                : "Nobody matching that filter has changed anything in the entries loaded so far. Load more, or clear the filter."}
            </p>
          )}

          <div className="ov-queue">
            {visible.map((entry) => (
              <div className="ov-qrow" key={entry.id} style={{ alignItems: "flex-start" }}>
                <span
                  className="ov-qrow__dot"
                  style={{ marginTop: 6, background: "var(--eos-fg-accent)" }}
                />
                <span style={{ minWidth: 0, flex: 1 }}>
                  <span className="ov-body" style={{ display: "block" }}>
                    {describe(entry)}
                  </span>
                  <span className="ov-muted">
                    <span title={entry.actor_id || undefined}>{actorLabel(entry)}</span>
                    {" - "}
                    {categoryLabel(entry.category)}
                    {entry.created_at ? ` - ${formatDateTime(entry.created_at)}` : ""}
                  </span>
                </span>
                <span className="ov-qrow__meta">
                  {entry.created_at ? formatRelative(entry.created_at) : "unknown"}
                </span>
              </div>
            ))}
          </div>

          {loading && <p className="ov-muted">Loading...</p>}

          {hasMore && !loading && (
            <div className="admin-actions">
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => load(cursor ?? undefined)}
              >
                Load more
              </button>
            </div>
          )}
        </Tile>

        <Tile span={4} title="What has been changing">
          {byCategory.length === 0 ? (
            <p className="ov-muted">Nothing loaded to summarise yet.</p>
          ) : (
            <>
              <div>
                {byCategory.map(([key, count]) => (
                  <KeyValue key={key} k={categoryLabel(key)} v={String(count)} />
                ))}
              </div>
              <Divider />
              <KeyValue
                k="Most recent"
                v={newest ? formatRelative(newest) : "unknown"}
              />
              <KeyValue k="People involved" v={String(actors.length)} />
            </>
          )}
          <Divider />
          <p className="ov-muted">
            These counts cover the entries loaded so far, not the whole year. Load more to
            widen them.
            {actorFilter ? " The area counts also respect the person filter above." : ""}
          </p>
        </Tile>
      </div>
    </div>
  );
}
