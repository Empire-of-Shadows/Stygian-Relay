/** Relay-specific wording for the overview and the analytics page. Plain language.
 *
 * ONE map for both pages. The analytics page used to carry a second, differently-worded
 * copy of the same three reasons ("Rate limited" / "Misconfigured rule" where the
 * overview said "Slowed down" / "Could not deliver"), so the same blocked message was
 * named two different things depending on which page you opened. The overview's plainer
 * wording won; the analytics page's longer explanations were kept as the help text.
 */

/**
 * How a blocked-message reason is written for an admin.
 *
 * The keys are the bot's own `METRIC_*` constants, which are the only values
 * `record_denial` is ever called with (`commands/forward/forward.py`). An
 * unknown reason falls back to the raw key rather than being hidden, so a new
 * bot-side counter shows up here instead of silently disappearing.
 *
 * `color` is for the breakdown bars only. It is a severity cue that always ships
 * alongside the written label, never the only thing distinguishing two rows.
 */
const REASON_META: Record<string, { label: string; help: string; color: string }> = {
  perm_failure: {
    label: "Could not deliver",
    help: "The destination channel is missing, the bot cannot post there, or the destination server no longer allows forwards from here.",
    color: "var(--danger)",
  },
  daily_limit_hit: {
    label: "Daily limit reached",
    help: "Skipped after this server hit its daily forward cap.",
    color: "var(--warning)",
  },
  rate_limited: {
    label: "Slowed down",
    help: "More than about ten messages a second arrived, and the extra ones were not copied.",
    color: "var(--warning)",
  },
};

export function reasonLabel(reason: string): string {
  return REASON_META[reason]?.label ?? reason;
}

export function reasonHelp(reason: string): string {
  return REASON_META[reason]?.help ?? "";
}

export function reasonColor(reason: string): string {
  return REASON_META[reason]?.color ?? "var(--muted)";
}

/** The rule caps a page shows, as the API sends them. */
export interface RuleCaps {
  /** How many rules may be switched on. */
  max_rules: number;
  /** How many active rules forward right now; null for no run-time cap. */
  run_max_rules: number | null;
  /** Premium ended and its features still work until grace_ends_at. */
  in_grace: boolean;
  /** Unix seconds; null while no end time is known yet. */
  grace_ends_at: number | null;
}

/** When the grace period after premium ended runs out, in words. */
export function graceEndText(caps: RuleCaps): string {
  return caps.grace_ends_at
    ? `until ${new Date(caps.grace_ends_at * 1000).toLocaleString()}`
    : "for 3 days after premium ended";
}

/**
 * "5 of 15 active", or, in the grace period after premium ended (when more rules forward
 * than may be switched on), both numbers in words: "5 on, up to 40 forward until <date>;
 * 3 can be switched on".
 */
export function activeRulesText(active: number, caps: RuleCaps): string {
  if (caps.in_grace && caps.run_max_rules !== null) {
    return `${active} on, up to ${caps.run_max_rules} forward ${graceEndText(caps)}; ${caps.max_rules} can be switched on`;
  }
  return `${active} of ${caps.max_rules} active`;
}

/** "premium, extra" -> "Premium, Extra". Falls back to "Free". */
export function planLabel(tier: string, tiers: string[]): string {
  const parts = tiers.length > 0 ? tiers : [tier || "free"];
  return parts
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(", ");
}
