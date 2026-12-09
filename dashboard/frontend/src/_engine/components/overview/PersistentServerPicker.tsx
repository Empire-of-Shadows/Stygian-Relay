/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import type { Guild } from "../../api/types";
import ConfirmDialog from "../ConfirmDialog";
import { useGuilds } from "./GuildContext";
import ServerPicker, { pickerMeta } from "./ServerPicker";

const GUILD_ROUTE_RE = /^\/(me|settings)\/guilds\/([^/]+)(\/.*)?$/;

/**
 * Compute the destination URL when the user picks another server (or "All servers")
 * from the persistent server selector, keeping them on the same section wherever
 * the target server supports it.
 */
export function resolveServerSwitchPath(
  pathname: string,
  search: string,
  guilds: Guild[],
  nextGuildId: string | null,
): string {
  if (nextGuildId === null) {
    return "/me";
  }

  const target = guilds.find((g) => g.id === nextGuildId) ?? null;
  const canManage = target?.panel_role === "admin" && !target?.setup_required;
  const setupRequired = Boolean(target?.setup_required);

  const match = pathname.match(GUILD_ROUTE_RE);
  if (match) {
    const area = match[1]; // "me" | "settings"
    const rawSubpath = match[3] || "/overview";

    if (area === "settings") {
      if (!canManage) {
        return `/me/guilds/${nextGuildId}/overview`;
      }
      // Collapse item-specific detail paths (e.g. /rules/:ruleId) back to their
      // parent list so switching servers never lands on a 404 rule ID.
      const segments = rawSubpath.split("/").filter(Boolean);
      const safeSubpath = segments.length > 1 ? `/${segments[0]}` : rawSubpath;
      const keepFrom = new URLSearchParams(search).get("from") === "overview";
      return `/settings/guilds/${nextGuildId}${safeSubpath}${keepFrom ? "?from=overview" : ""}`;
    }

    // Member area: /me/guilds/:guildId/<subpage>
    if (setupRequired) {
      return `/me/guilds/${nextGuildId}/overview`;
    }
    return `/me/guilds/${nextGuildId}${rawSubpath}`;
  }

  // On /settings hub, jump straight into the target server's settings when allowed.
  if (pathname === "/settings" && canManage) {
    return `/settings/guilds/${nextGuildId}/settings`;
  }

  return `/me/guilds/${nextGuildId}/overview`;
}

interface PersistentServerPickerProps {
  /** Optional override for the guild list (defaults to GuildContext). */
  guilds?: Guild[];
  /** Optional override for botName (defaults to GuildContext). */
  botName?: string;
}

/**
 * Location-aware ServerPicker that stays visible across /me, per-guild member
 * pages, and per-guild admin pages, keeping track of which page the user is on
 * when switching servers.
 *
 * A switch remounts the page, so when the page has registered unsaved edits
 * (`useUnsavedGuard`) the switch waits for an answer first: "Discard and switch"
 * goes, "Stay" (or Escape) keeps the page, its draft and the selected server.
 */
export default function PersistentServerPicker({
  guilds: overrideGuilds,
  botName: overrideBotName,
}: PersistentServerPickerProps = {}) {
  const ctx = useGuilds();
  const location = useLocation();
  const navigate = useNavigate();
  /** Where a switch is waiting to go while the admin decides about unsaved edits. */
  const [pendingDest, setPendingDest] = useState<string | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  const guilds = overrideGuilds ?? ctx.guilds;
  const botName = overrideBotName ?? ctx.botName;

  const match = location.pathname.match(GUILD_ROUTE_RE);
  const selectedGuildId = match ? match[2] : null;
  const selectedGuild = guilds.find((g) => g.id === selectedGuildId) ?? null;

  const handleSelect = (nextGuildId: string | null) => {
    if (nextGuildId === selectedGuildId) return;
    const dest = resolveServerSwitchPath(
      location.pathname,
      location.search,
      guilds,
      nextGuildId,
    );
    if (ctx.hasUnsavedChanges()) {
      // The list item that was clicked is about to unmount with the popover, so
      // focus goes to the picker button first: the dialog hands focus back to
      // whatever held it when it opened.
      buttonRef.current?.focus();
      setPendingDest(dest);
      return;
    }
    navigate(dest);
  };

  const discardAndSwitch = () => {
    const dest = pendingDest;
    setPendingDest(null);
    if (dest !== null) navigate(dest);
  };

  return (
    <>
      <ServerPicker
        guilds={guilds}
        selectedGuildId={selectedGuildId}
        onSelect={handleSelect}
        meta={pickerMeta(selectedGuild, guilds.length, botName)}
        buttonRef={buttonRef}
      />
      <ConfirmDialog
        open={pendingDest !== null}
        title="Switch server?"
        message="You have unsaved changes on this page. Switch server and discard them?"
        confirmLabel="Discard and switch"
        cancelLabel="Stay"
        destructive
        onConfirm={discardAndSwitch}
        onCancel={() => setPendingDest(null)}
      />
    </>
  );
}
