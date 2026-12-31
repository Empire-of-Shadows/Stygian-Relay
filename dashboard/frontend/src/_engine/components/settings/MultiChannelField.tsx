/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId, type ReactNode } from "react";
import type { Channel } from "../../api/types";

/*
 * A list of channels, drawn like MultiRoleField (2026-12-29, moved here as it was from
 * TheCodex, whose Embed Channels it was written for).
 *
 * A listed channel that is not in `channels` (deleted since) stays listed and is shown, so
 * nothing leaves the list without somebody unticking it. The order is the server's.
 */

const FORUM_TYPES = [15, 16];
const VOICE_TYPES = [2, 13];

function kindNote(type: number): string {
  if (type === 5) return " (announcement)";
  if (FORUM_TYPES.includes(type)) return " (forum)";
  if (VOICE_TYPES.includes(type)) return " (voice)";
  return "";
}

export function MultiChannelField({
  label,
  description,
  value,
  channels,
  max,
  onChange,
}: {
  label: string;
  description?: ReactNode;
  value: string[];
  /** Every channel that can be listed; empty when they could not be read. */
  channels: Channel[];
  max: number;
  onChange: (v: string[]) => void;
}) {
  const id = useId();
  const selected = new Set(value);
  const known = new Set(channels.map((c) => c.id));
  const rows: { id: string; text: string }[] = [
    ...value
      .filter((v) => !known.has(v))
      .map((v) => ({ id: v, text: channels.length ? `Deleted channel (${v})` : `Listed channel (${v})` })),
    ...channels.map((c) => ({ id: c.id, text: `#${c.name}${kindNote(c.type)}` })),
  ];
  const full = selected.size >= max;
  const toggle = (channelId: string) =>
    onChange(selected.has(channelId) ? value.filter((v) => v !== channelId) : [...value, channelId]);
  return (
    <div className="eos-field">
      <label id={`${id}-label`}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <div
        role="group"
        aria-labelledby={`${id}-label`}
        aria-describedby={description ? `${id}-desc` : undefined}
        style={{
          maxHeight: 220,
          overflowY: "auto",
          border: "1px solid var(--border, #2a2a2a)",
          borderRadius: 6,
          padding: 8,
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
        {channels.length === 0 && (
          <p className="eos-muted" style={{ margin: 0 }}>
            The channel list could not be read. Reload the page to try again.
          </p>
        )}
        {rows.map((row) => {
          const checked = selected.has(row.id);
          const off = !checked && full;
          return (
            <label
              key={row.id}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                cursor: off ? "not-allowed" : "pointer",
                opacity: off ? 0.5 : 1,
              }}
            >
              <input type="checkbox" checked={checked} disabled={off} onChange={() => toggle(row.id)} />
              <span>{row.text}</span>
            </label>
          );
        })}
      </div>
      <p className="eos-muted" style={{ marginTop: 6, marginBottom: 0 }}>
        {selected.size} selected / {max} max
      </p>
    </div>
  );
}
