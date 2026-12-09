/*
 * The ONE place a recorded feature name becomes words a person reads.
 *
 * The bot records each slash command by its qualified name ("admin panel") and
 * each button or menu by a stable prefix of its id ("relay:help:category");
 * the API hands those raw names over unchanged. Anything not listed here is
 * shown as its raw name, so a feature the bot starts counting tomorrow still
 * appears, just without a friendly label until one is added below.
 */

const COMMAND_LABELS: Record<string, string> = {
  help: "/help",
  privacy: "/privacy",
  "admin panel": "/admin panel",
  "premium status": "/premium status",
  "premium-admin reconcile": "/premium-admin reconcile",
  "premium-admin health": "/premium-admin health",
  "premium-admin list": "/premium-admin list",
  "premium-admin grant": "/premium-admin grant",
  "premium-admin revoke": "/premium-admin revoke",
  "premium-admin test grant": "/premium-admin test grant",
  "premium-admin test revoke": "/premium-admin test revoke",
};

const COMPONENT_LABELS: Record<string, string> = {
  "relay:help:category": "Help topic menu",
  "relay:help:close": "Help close button",
  "eos:privacy:tab": "Privacy tab",
  "eos:privacy:toggle": "Privacy toggle",
  "eos:privacy:scope": "Privacy scope switch",
  "eos:privacy:delete": "Privacy erase button",
  "eos:privacy:close": "Privacy close button",
};

const FEATURE_GROUP_LABELS: Record<string, string> = {
  relay: "Message Relay",
  admin: "Admin Panel",
  privacy: "Privacy",
  premium: "Premium",
  help: "Help",
};

const FEATURE_METRIC_LABELS: Record<string, string> = {
  forwarded: "Messages forwarded",
  rule_wizard: "Rule wizard actions",
  panel_open: "Panel opened",
  panel_action: "Panel actions",
  status: "Status checks",
  // Until 2026-12-09 every /premium-admin command, refused or not, was "admin".
  // Since then its views and its actions are counted apart, an action only once
  // it took effect.
  admin: "Admin actions",
  health_viewed: "Reconcile health checks",
  grants_listed: "Grant lists viewed",
  reconciled: "Reconciles that changed something",
  granted: "Premium granted by hand",
  revoked: "Hand grants removed",
  test_granted: "Test entitlements created",
  test_revoked: "Test entitlements deleted",
  view: "Views",
  interact: "Menu interactions",
  use: "Uses",
};

export function featureGroupLabel(key: string): string {
  const known = FEATURE_GROUP_LABELS[key];
  if (known) return known;
  const cleaned = words(key);
  return cleaned ? cleaned.charAt(0).toUpperCase() + cleaned.slice(1) : key;
}

export function featureMetricLabel(metric: string): string {
  const known = FEATURE_METRIC_LABELS[metric];
  if (known) return known;
  const cleaned = words(metric);
  return cleaned ? cleaned.charAt(0).toUpperCase() + cleaned.slice(1) : metric;
}

/** "panel_roles" -> "panel roles". */
function words(part: string): string {
  return part.replace(/[_-]+/g, " ").trim();
}

/** A readable label for a recorded command or button name; the raw name when unknown. */
export function featureLabel(name: string): string {
  const known = COMMAND_LABELS[name] ?? COMPONENT_LABELS[name];
  if (known) return known;
  // The admin panel's own buttons: eos:<module>:<action>.
  const panel = /^eos:([^:]+):([^:]+)$/.exec(name);
  if (panel) {
    if (panel[1] === "relayrule") {
      const action = words(panel[2]);
      return action ? `Rule wizard: ${action}` : name;
    }
    const label = `${words(panel[1])} ${words(panel[2])}`.trim();
    return label ? `Admin panel: ${label}` : name;
  }
  return name;
}
