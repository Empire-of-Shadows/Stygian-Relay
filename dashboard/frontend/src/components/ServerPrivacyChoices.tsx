import { ToggleField } from "../_engine/components/settings/fields";

/*
 * The privacy page's "Per-server choices": switches a member set for ONE server
 * with /privacy in Discord. Same switches and labels as the account-wide block;
 * each server is a fieldset named by its legend, so a screen reader announces
 * which server a switch belongs to.
 *
 * A member can only change a server listed here. A new per-server choice is made
 * with /privacy in that server (the session's server list carries no bot
 * presence, so offering every server here would offer some the bot is not in).
 */

export interface SwitchDef<K extends string> {
  key: K;
  label: string;
}

export interface ServerSwitches<K extends string> {
  id: string;
  name: string | null;
  flags: Record<K, boolean>;
}

/** The switches whose value differs between two maps - what a save sends. */
export function changedSwitches<K extends string>(
  before: Record<K, boolean> | undefined,
  after: Record<K, boolean>,
): Partial<Record<K, boolean>> {
  const out: Partial<Record<K, boolean>> = {};
  for (const key of Object.keys(after) as K[]) {
    if (!before || before[key] !== after[key]) out[key] = after[key];
  }
  return out;
}

export default function ServerPrivacyChoices<K extends string>({
  servers,
  switches,
  master,
  masterNote,
  disabled,
  onChange,
}: {
  servers: ServerSwitches<K>[];
  switches: SwitchDef<K>[];
  /** A switch that covers all the others in that server, as on the account-wide block. */
  master?: SwitchDef<K>;
  /** Shown under a server whose master switch is on. */
  masterNote?: string;
  disabled: boolean;
  onChange: (serverId: string, key: K, value: boolean) => void;
}) {
  if (servers.length === 0) {
    return (
      <p className="ov-muted">
        You have not made any choice for a single server. To make one, use /privacy in
        that server on Discord; it then shows here, where you can turn it off or on again.
      </p>
    );
  }

  return (
    <>
      {servers.map((server) => {
        const covered = master ? server.flags[master.key] : false;
        return (
          <fieldset
            key={server.id}
            style={{ border: 0, margin: "12px 0 0", padding: 0, minWidth: 0 }}
          >
            <legend className="ov-card__title" style={{ padding: 0 }}>
              {server.name ?? `Server ${server.id}`}
            </legend>
            {master && (
              <ToggleField
                label={master.label}
                value={server.flags[master.key]}
                disabled={disabled}
                onChange={(v) => onChange(server.id, master.key, v)}
              />
            )}
            {covered && masterNote && <p className="ov-muted">{masterNote}</p>}
            {switches.map((sw) => (
              <ToggleField
                key={sw.key}
                label={sw.label}
                value={covered || server.flags[sw.key]}
                disabled={covered || disabled}
                onChange={(v) => onChange(server.id, sw.key, v)}
              />
            ))}
          </fieldset>
        );
      })}
    </>
  );
}
