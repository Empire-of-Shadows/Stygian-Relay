import { Fragment, useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { Channel, ConfigPatch, GuildConfig, GuildOverview, Role } from "../api/types";
import { formatError } from "../_engine/api/formatError";
import { DashHero } from "../_engine/components/DashHero";
import { useGuilds, useUnsavedGuard } from "../_engine/components/overview/GuildContext";
import {
  ChannelField,
  Fieldset,
  FRow,
  PickerStatusProvider,
  RoleField,
  TextareaField,
  ToggleField,
} from "../_engine/components/settings/fields";
import { EntityCreatorProvider } from "../_engine/components/settings/create";
import { usePageCreator } from "../hooks/useEntityCreator";
import ContextColumn from "../components/settings/ContextColumn";
import ConfirmDialog from "../components/ConfirmDialog";
import { AdminNav, useAdminHref } from "../components/AdminNav";
import { PermissionIncidents } from "../_engine/components/permissions/PermissionIncidents";
import { PermissionSaveNotices, usePermissionSave } from "../_engine/components/permissions/PermissionSave";

/*
 * Server settings.
 *
 * This replaced a single card holding four raw snowflake boxes. The layout is
 * now the shared rail + reading-width form column + context column: the rail
 * says what state each area is in, the form asks for one area at a time, and
 * the context column shows what that area is actually doing right now.
 *
 * Every setting that was here before is still here and still writes the same
 * field through the same PUT. Two of them became pickers instead of snowflake
 * boxes, matching what the Discord admin panel already offered for the same two
 * settings. Nothing autosaves; each area has its own Save button, and editing
 * one area never discards unsaved edits in another.
 */

// ---------------------------------------------------------------------------
// Rail definition
// ---------------------------------------------------------------------------

type Slug = "forwarding" | "cross_server" | "logging" | "holiday_art" | "access";

/** The draft fields each rail entry owns. Save and dirty-checking both use it. */
type DraftField =
  | "forwarding_enabled"
  | "notify_on_error"
  | "holiday_art_enabled"
  | "inbound_text"
  | "master_log_channel_id"
  | "manager_role_id";

interface Draft {
  forwarding_enabled: boolean;
  notify_on_error: boolean;
  holiday_art_enabled: boolean;
  master_log_channel_id: string | null;
  manager_role_id: string | null;
  /** Kept as raw text so a half-typed list is not thrown away on every stroke. */
  inbound_text: string;
}

interface RailItem {
  slug: Slug;
  label: string;
  title: string;
  blurb: string;
  fields: DraftField[];
  /** Terms the rail search box matches on. */
  search: string[];
}

const RAIL_GROUPS: { name: string; items: RailItem[] }[] = [
  {
    name: "Relay",
    items: [
      {
        slug: "forwarding",
        label: "Forwarding",
        title: "Forwarding",
        blurb:
          "The master switch for this server, the same one as Message Forwarding in the Discord panel. With it off, no rule fires and nothing is copied anywhere, however many rules you have. The daily limit notice is the short in-channel message the bot posts when the daily cap is reached.",
        fields: ["forwarding_enabled", "notify_on_error"],
        search: [
          "Forwarding enabled",
          "Master switch",
          "Turn the bot on or off",
          "Daily limit notice",
          "Notify on error",
          "Daily cap warning",
        ],
      },
      {
        slug: "cross_server",
        label: "Cross-server",
        title: "Cross-server forwarding",
        blurb:
          "Which other servers are allowed to forward messages into this one. This is your side of the handshake: a rule in another server only reaches you if that server's ID is listed here. Leave it empty to block every inbound forward. Rules that stay inside this server are unaffected.",
        fields: ["inbound_text"],
        search: [
          "Inbound allowlist",
          "Allowed inbound guilds",
          "Cross-guild forwarding",
          "Servers allowed to forward in",
        ],
      },
      {
        slug: "logging",
        label: "Activity log",
        title: "Activity log",
        blurb:
          "A channel where the bot posts the rules it had to switch off after repeated delivery failures, and premium changes. Leave it unset and the bot simply keeps quiet.",
        fields: ["master_log_channel_id"],
        search: ["Log channel", "Master log channel", "Activity log", "Where errors are posted"],
      },
      {
        slug: "holiday_art",
        label: "Holiday Artwork",
        title: "Holiday Artwork",
        blurb:
          "The pictures in the bot's messages change for the holidays: Halloween all of October, Christmas from December 1 to 25, and New Year from December 26 to January 3. The bot's avatar and banner are not part of this setting.",
        fields: ["holiday_art_enabled"],
        search: ["Halloween", "Christmas", "New Year", "Seasonal pictures"],
      },
    ],
  },
  {
    name: "Access",
    items: [
      {
        slug: "access",
        label: "Who can manage",
        title: "Who can manage",
        blurb:
          "Members with this role get the same access to the admin panel and this dashboard as someone with Manage Server. It is full access, not a limited tier. Only members with Manage Server can change it. Everyone else sees nothing here.",
        fields: ["manager_role_id"],
        search: [
          "Manager role",
          "Who can manage",
          "Panel access",
          "Admin role",
          "Delegate access",
        ],
      },
    ],
  },
];

const RAIL_ITEMS: RailItem[] = RAIL_GROUPS.flatMap((group) => group.items);

const DEFAULT_SLUG: Slug = "forwarding";

function parseSlug(raw: string | null): Slug {
  const hit = RAIL_ITEMS.find((item) => item.slug === raw);
  return hit ? hit.slug : DEFAULT_SLUG;
}

/** Terms that reach the two rail links out of this page. */
const RULES_SEARCH = ["Forwarding rules", "Routes", "Source channel", "Destination channel"];
const AUDIT_SEARCH = ["Audit log", "History of changes", "Who changed a setting and when"];

// ---------------------------------------------------------------------------
// Draft helpers
// ---------------------------------------------------------------------------

/** The list, parsed the same way the old single form parsed it. */
export function parseGuildIds(raw: string): string[] {
  return raw.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
}

function toDraft(config: GuildConfig): Draft {
  const features = config.features;
  return {
    // The forwarder's own switch - the one the Discord panel writes. The API reads a
    // missing switch as on, matching the bot.
    forwarding_enabled: features?.forwarding_enabled ?? true,
    notify_on_error: features?.notify_on_error ?? true,
    holiday_art_enabled: features?.holiday_art_enabled ?? true,
    master_log_channel_id: config.master_log_channel_id ?? null,
    manager_role_id: config.manager_role_id ?? null,
    inbound_text: (config.inbound_allowed_guilds ?? []).join(", "),
  };
}

function fieldDirty(field: DraftField, draft: Draft, saved: Draft): boolean {
  if (field === "inbound_text") {
    // Compared as parsed lists, so re-typing the same ids with different
    // spacing is not a change - exactly what the old form did.
    return (
      JSON.stringify(parseGuildIds(draft.inbound_text)) !==
      JSON.stringify(parseGuildIds(saved.inbound_text))
    );
  }
  return draft[field] !== saved[field];
}

/** The wire patch for one rail entry - only the fields that changed. */
function patchFor(item: RailItem, draft: Draft, saved: Draft): ConfigPatch {
  const patch: ConfigPatch = {};
  for (const field of item.fields) {
    if (!fieldDirty(field, draft, saved)) continue;
    if (
      field === "forwarding_enabled" ||
      field === "notify_on_error" ||
      field === "holiday_art_enabled"
    ) {
      // Sent as a features patch, which the API expands to dotted
      // `features.<switch>` writes - only the switches that changed.
      patch.features = { ...(patch.features ?? {}), [field]: draft[field] };
    } else if (field === "master_log_channel_id") {
      patch.master_log_channel_id = draft.master_log_channel_id || null;
    } else if (field === "manager_role_id") {
      patch.manager_role_id = draft.manager_role_id || null;
    } else if (field === "inbound_text") {
      patch.inbound_allowed_guilds = parseGuildIds(draft.inbound_text);
    }
  }
  return patch;
}

/** No section has permission warnings of its own to read; a refused save still shows here. */
const NO_FEATURES: Record<Slug, readonly string[]> = {
  forwarding: [], cross_server: [], logging: [], holiday_art: [], access: [],
};

/**
 * Options for a picker, guaranteeing the value already saved is one of them.
 *
 * The channel and role listings are filtered (text channels only; no managed or
 * @everyone roles), so a value saved from Discord's own admin panel can be
 * absent from the list. Without this the select would fall back to "not set"
 * and the next save would silently clear a setting nobody touched.
 */
function withSavedOption<T extends { id: string; name: string }>(
  options: T[],
  savedId: string | null,
  make: (id: string) => T,
): T[] {
  if (!savedId || options.some((option) => option.id === savedId)) return options;
  return [...options, make(savedId)];
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function ConfigPage() {
  const { guildId } = useParams<{ guildId: string }>();
  const { guilds } = useGuilds();
  const guildName = guilds.find((g) => g.id === guildId)?.name ?? "Server";
  const [searchParams, setSearchParams] = useSearchParams();
  const adminHref = useAdminHref();

  const [config, setConfig] = useState<GuildConfig | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saved, setSaved] = useState<Draft | null>(null);
  const [channels, setChannels] = useState<Channel[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [channelsFailed, setChannelsFailed] = useState(false);
  const [rolesFailed, setRolesFailed] = useState(false);
  const [overview, setOverview] = useState<GuildOverview | null>(null);
  const [savingSlug, setSavingSlug] = useState<Slug | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [message, setMessage] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [query, setQuery] = useState("");
  // The rail entry a click is trying to move to while the current one has unsaved edits.
  // Held rather than navigated to immediately, so the dialog can offer to stay.
  const [pendingSlug, setPendingSlug] = useState<Slug | null>(null);

  const creator = usePageCreator(guildId, setChannels, setRoles);

  const slug = parseSlug(searchParams.get("s"));

  useEffect(() => {
    if (!guildId) return;
    setMessage(null);
    setLoadError(null);

    api.config(guildId)
      .then((c) => {
        setConfig(c);
        const next = toDraft(c);
        setDraft(next);
        setSaved(next);
      })
      .catch((e) => setLoadError(formatError(e)));

    // Loaded separately from the config so a permission problem on one of them
    // cannot blank the page. When one fails the picker says so rather than
    // showing an empty dropdown that reads as "this server has none".
    api.channels(guildId)
      .then((list) => { setChannels(list); setChannelsFailed(false); })
      .catch(() => { setChannels([]); setChannelsFailed(true); });

    api.roles(guildId)
      .then((list) => { setRoles(list); setRolesFailed(false); })
      .catch(() => { setRoles([]); setRolesFailed(true); });

    // Optional. The context column drops the rows it cannot fill.
    api.overview(guildId)
      .then(setOverview)
      .catch(() => setOverview(null));
  }, [guildId]);

  const channelOptions = useMemo(
    () => withSavedOption(
      channels,
      saved?.master_log_channel_id ?? null,
      (id) => ({ id, name: `channel ${id}`, type: 0, parent_id: null, position: -1 }),
    ),
    [channels, saved],
  );

  const roleOptions = useMemo(
    () => withSavedOption(
      roles,
      saved?.manager_role_id ?? null,
      (id) => ({ id, name: `Role ${id}`, color: 0, position: -1 }),
    ),
    [roles, saved],
  );

  // Any rail entry with unsaved edits, by the same field check as isDirty below
  // (here because a hook cannot follow the early returns). A server switch from
  // the picker drops the draft, so it asks first.
  useUnsavedGuard(
    draft !== null &&
      saved !== null &&
      RAIL_ITEMS.some((item) => item.fields.some((field) => fieldDirty(field, draft, saved))),
  );

  // A save refused because the bot lacks a permission, with its Grant permissions button,
  // and the notices Discord refused in the log channel.
  const section = RAIL_ITEMS.find((item) => item.slug === slug) ?? RAIL_ITEMS[0];
  const permission = usePermissionSave<Slug, ConfigPatch, { ok: boolean; permission_warnings?: unknown }>({
    guildId: guildId ?? "",
    slug,
    features: NO_FEATURES,
    draft: draft && saved ? patchFor(section, draft, saved) : null,
    send: (patch) => api.saveConfig(guildId!, patch),
  });
  const channelNames = useMemo(
    () => Object.fromEntries(channels.map((c) => [c.id, c.name])),
    [channels],
  );

  if (!guildId) return null;

  const hero = (
    <DashHero
      eyebrow={guildName}
      title="Server settings"
      sub="Configure forwarding, cross-server access, activity logging, and manager permissions."
    />
  );

  if (loadError) {
    return (
      <div className="page">
        {hero}
        <AdminNav guildId={guildId} />
        <div className="alert danger" role="alert">{loadError}</div>
      </div>
    );
  }

  if (!config || !draft || !saved) {
    return (
      <div className="page">
        {hero}
        <AdminNav guildId={guildId} />
        <p className="muted">Loading settings...</p>
      </div>
    );
  }

  const isDirty = (item: RailItem): boolean =>
    item.fields.some((field) => fieldDirty(field, draft, saved));

  const active = RAIL_ITEMS.find((item) => item.slug === slug) ?? RAIL_ITEMS[0];
  const activeDirty = isDirty(active);

  // Functional: a Create button answers seconds later and must not undo what was edited since.
  const update = (patch: Partial<Draft>) =>
    setDraft((prev) => (prev ? { ...prev, ...patch } : prev));

  const goTo = (next: Slug) => {
    setSearchParams(
      (prev) => {
        const params = new URLSearchParams(prev);
        params.set("s", next);
        return params;
      },
      { replace: true },
    );
  };

  /**
   * Switching rail entries with unsaved edits in the current one.
   *
   * The edits are NOT lost either way - the draft for every entry lives in one state
   * object and survives the switch, which is why the dialog offers "leave them" rather
   * than "discard". It exists because a rail entry showing "Unsaved" that you navigated
   * away from is easy to forget about, and this is the moment to notice.
   */
  const requestGoTo = (next: Slug) => {
    if (next === slug) return;
    if (activeDirty) {
      setPendingSlug(next);
      return;
    }
    goTo(next);
  };

  /** After a save of one rail entry went through: read the stored config back. */
  const finishSave = async (item: RailItem, result: { ok: boolean }) => {
    permission.afterSave(item.slug, result);
    const updated = await api.config(guildId);
    const fresh = toDraft(updated);
    setConfig(updated);
    setSaved(fresh);
    // Only the fields just saved take the server's version; unsaved edits in
    // the other rail entries are left exactly as the admin typed them.
    const picked = Object.fromEntries(
      item.fields.map((field) => [field, fresh[field]]),
    ) as Partial<Draft>;
    setDraft((prev) => (prev ? { ...prev, ...picked } : fresh));
    setMessage({ kind: "success", text: `Saved ${item.title.toLowerCase()}.` });
    // The context column reads live state, so refresh it after a write.
    api.overview(guildId).then(setOverview).catch(() => {});
  };

  const save = async (item: RailItem) => {
    const patch = patchFor(item, draft, saved);
    if (Object.keys(patch).length === 0) return;
    setSavingSlug(item.slug);
    setMessage(null);
    permission.clearProblem();
    try {
      await finishSave(item, await api.saveConfig(guildId, patch));
    } catch (e) {
      // A missing bot permission is shown under the form, with its Grant button.
      if (!permission.refuse(e, { slug: item.slug, patch })) {
        setMessage({ kind: "danger", text: formatError(e, "Save failed.") });
      }
    } finally {
      setSavingSlug(null);
    }
  };

  const q = query.trim().toLowerCase();
  const itemMatches = (item: RailItem): boolean => {
    if (!q) return true;
    if (item.label.toLowerCase().includes(q)) return true;
    if (item.title.toLowerCase().includes(q)) return true;
    return item.search.some((term) => term.toLowerCase().includes(q));
  };
  const rulesMatches = !q || RULES_SEARCH.some((term) => term.toLowerCase().includes(q));
  const auditMatches = !q || AUDIT_SEARCH.some((term) => term.toLowerCase().includes(q));
  const anyMatch = RAIL_ITEMS.some(itemMatches) || rulesMatches || auditMatches;

  return (
    <div className="page">
      {hero}
      <AdminNav guildId={guildId} />

      {message && (
        // A failed save is announced as an alert, not a status: a screen reader must
        // interrupt for "your change was not saved", where "Saved forwarding" can wait
        // for a natural pause.
        <div
          className={`alert ${message.kind}`}
          role={message.kind === "danger" ? "alert" : "status"}
        >
          {message.text}
        </div>
      )}

      <div className="set-layout">
        <div>
          <div className="set-search">
            <span className="set-search__i" aria-hidden="true">&#8981;</span>
            <input
              type="search"
              value={query}
              placeholder="Search settings"
              aria-label="Search settings"
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <nav className="set-rail" aria-label="Settings sections">
            {RAIL_GROUPS.map((group) => {
              const items = group.items.filter(itemMatches);
              const showRules = group.name === "Relay" && rulesMatches;
              const showAudit = group.name === "Access" && auditMatches;
              if (items.length === 0 && !showRules && !showAudit) return null;
              return (
                <Fragment key={group.name}>
                  <div className="set-rail__grp">{group.name}</div>
                  {items.map((item) => {
                    const badge = isDirty(item)
                      ? { text: "Unsaved", tone: "warn" }
                      : railBadge(item.slug, draft, overview);
                    return (
                      <button
                        key={item.slug}
                        type="button"
                        className={"set-rail__item" + (item.slug === slug ? " is-active" : "")}
                        aria-current={item.slug === slug ? "page" : undefined}
                        onClick={() => requestGoTo(item.slug)}
                      >
                        <span>{item.label}</span>
                        <span
                          className={
                            "set-rail__badge" + (badge.tone ? ` set-rail__badge--${badge.tone}` : "")
                          }
                        >
                          {badge.text}
                        </span>
                      </button>
                    );
                  })}
                  {showRules && (
                    <Link className="set-rail__item" to={adminHref(`/settings/guilds/${guildId}/rules`)}>
                      <span>Forwarding rules</span>
                    </Link>
                  )}
                  {showAudit && (
                    <Link className="set-rail__item" to={adminHref(`/settings/guilds/${guildId}/audit-log`)}>
                      <span>Audit log</span>
                    </Link>
                  )}
                </Fragment>
              );
            })}
            {!anyMatch && (
              <p className="set-rail__empty">Nothing here matches "{query.trim()}".</p>
            )}
          </nav>
        </div>

        <PickerStatusProvider value={{ channelsFailed, rolesFailed }}>
        <EntityCreatorProvider value={creator}>
          <div className="set-main">
            <div className="set-head">
              <h1>{active.title}</h1>
              <p>{active.blurb}</p>
            </div>

            {slug === "forwarding" && (
              <Fieldset title="Switches">
                <FRow full>
                  <ToggleField
                    label="Forward messages in this server"
                    value={draft.forwarding_enabled}
                    onChange={(v) => update({ forwarding_enabled: v })}
                    description="Off means no rule fires, whatever it is set to."
                  />
                  <ToggleField
                    label="Post a notice when the daily cap is reached"
                    value={draft.notify_on_error}
                    onChange={(v) => update({ notify_on_error: v })}
                    description="A short message in the source channel when the daily cap is hit, so nobody wonders where their message went. It deletes itself after a minute."
                  />
                </FRow>
              </Fieldset>
            )}

            {slug === "cross_server" && (
              <Fieldset title="Inbound allowlist">
                <FRow full>
                  <TextareaField
                    label="Server IDs allowed to forward into this server"
                    value={draft.inbound_text}
                    onChange={(v) => update({ inbound_text: v })}
                    placeholder="123456789012345678, 234567890123456789"
                    description="Separate IDs with commas or spaces. Empty blocks every inbound forward from another server."
                    rows={3}
                  />
                </FRow>
                <p className="eos-muted" style={{ margin: 0 }}>
                  {parseGuildIds(draft.inbound_text).length === 0
                    ? "No other server may forward into this one."
                    : `${parseGuildIds(draft.inbound_text).length} server ID(s) listed.`}
                </p>
              </Fieldset>
            )}

            {slug === "logging" && (
              <Fieldset title="Where the bot writes">
                <FRow full>
                  <ChannelField
                    label="Log channel"
                    value={draft.master_log_channel_id}
                    channels={channelOptions}
                    channelTypes={[0, 5]}
                    onChange={(v) => update({ master_log_channel_id: v })}
                    description="Text and announcement channels, matching what the Discord admin panel offers."
                  />
                </FRow>
              </Fieldset>
            )}

            {slug === "holiday_art" && (
              <Fieldset title="Pictures">
                <FRow full>
                  <ToggleField
                    label="Show holiday pictures in this server"
                    value={draft.holiday_art_enabled}
                    onChange={(v) => update({ holiday_art_enabled: v })}
                    description="Off keeps the standard pictures all year."
                  />
                </FRow>
              </Fieldset>
            )}

            {slug === "access" && (
              <Fieldset title="Delegated access">
                <FRow full>
                  <RoleField
                    label="Manager role"
                    value={draft.manager_role_id}
                    roles={roleOptions}
                    onChange={(v) => update({ manager_role_id: v })}
                    description="One role only. Holding it is the same as having Manage Server as far as this bot is concerned. Changing it needs Manage Server itself."
                  />
                </FRow>
              </Fieldset>
            )}

            {slug === "logging" && (
              <PermissionIncidents
                guildId={guildId}
                incidents={permission.incidents}
                onIncidents={permission.setIncidents}
                features={["log_channel"]}
                channelNames={channelNames}
              />
            )}
            <PermissionSaveNotices
              save={permission}
              onSaved={(refused, result) => {
                const item = RAIL_ITEMS.find((i) => i.slug === refused.slug) ?? active;
                finishSave(item, result).catch((e) =>
                  setMessage({ kind: "danger", text: formatError(e, "Save failed.") }));
              }}
              channelNames={channelNames}
            />

            <div className="savebar">
              <button
                type="button"
                className="btn btn-primary"
                disabled={!activeDirty || savingSlug === active.slug}
                onClick={() => save(active)}
              >
                {savingSlug === active.slug ? "Saving..." : "Save"}
              </button>
              <span className="muted" style={{ fontSize: 13 }}>
                {activeDirty ? "Unsaved changes" : "Everything here is saved"}
              </span>
            </div>
          </div>
        </EntityCreatorProvider>
        </PickerStatusProvider>

        <aside className="set-ctx" aria-label="Current state">
          <ContextColumn
            slug={slug}
            draft={draft}
            channels={channelOptions}
            roles={roleOptions}
            overview={overview}
          />
        </aside>
      </div>

      <ConfirmDialog
        open={pendingSlug !== null}
        title={`Leave ${active.title.toLowerCase()} with unsaved changes?`}
        message={
          "Your edits are kept while you are on this page, so you can come back and save " +
          "them. They are only lost if you reload or close the tab without saving."
        }
        confirmLabel="Switch anyway"
        cancelLabel="Stay and save"
        onConfirm={() => {
          if (pendingSlug) goTo(pendingSlug);
          setPendingSlug(null);
        }}
        onCancel={() => setPendingSlug(null)}
      />
    </div>
  );
}

/**
 * What the rail badge says about an area.
 *
 * "Set up" is the load-bearing one: switched on but missing the thing it cannot
 * run without, which is the state that looks fine and silently does nothing. Forwarding
 * switched on with no active rule is exactly that state - the master switch reads "On",
 * the server reports itself healthy, and not one message is being copied anywhere.
 *
 * The rule count comes from the overview the page already loads for its context column,
 * so this costs no extra request. When the overview did not load, the badge falls back to
 * the plain On/Off it always showed rather than guessing.
 */
function railBadge(
  slug: Slug,
  draft: Draft,
  overview: GuildOverview | null,
): { text: string; tone: string } {
  switch (slug) {
    case "forwarding": {
      if (!draft.forwarding_enabled) return { text: "Off", tone: "" };
      const active = overview?.rules?.active;
      if (typeof active === "number" && active === 0) {
        return { text: "Set up", tone: "warn" };
      }
      return { text: "On", tone: "ok" };
    }
    case "cross_server": {
      const count = parseGuildIds(draft.inbound_text).length;
      return count > 0 ? { text: String(count), tone: "ok" } : { text: "None", tone: "" };
    }
    case "logging":
      return draft.master_log_channel_id
        ? { text: "On", tone: "ok" }
        : { text: "Off", tone: "" };
    case "holiday_art":
      return draft.holiday_art_enabled ? { text: "On", tone: "ok" } : { text: "Off", tone: "" };
    case "access":
      return draft.manager_role_id ? { text: "1 role", tone: "ok" } : { text: "None", tone: "" };
  }
}
