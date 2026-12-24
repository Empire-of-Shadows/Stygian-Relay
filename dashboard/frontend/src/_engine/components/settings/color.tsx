/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId } from "react";

/*
 * Colour picker (moved into the engine 2026-12-24 from TheDecree, where it sets the
 * accent colour of every posted quote).
 *
 * The colour is stored as an integer (0xRRGGBB, the way Discord takes an embed colour)
 * and edited as a hex swatch. While nothing is saved (null) the swatch shows `fallback`
 * and the text beside it says `fallbackText`; once a colour is saved the text is its hex
 * code. Picking a colour always hands back an integer, never null: 0 is black.
 */

export const COLOR_FALLBACK = "#5865f2";
export const COLOR_FALLBACK_TEXT = "Default colour";

/** "#rrggbb" for a stored colour; `fallback` while none is stored. */
export function colorHex(value: number | null, fallback: string = COLOR_FALLBACK): string {
  return value == null ? fallback : `#${(value & 0xffffff).toString(16).padStart(6, "0")}`;
}

export function ColorField({
  label,
  value,
  onChange,
  disabled,
  description,
  fallback = COLOR_FALLBACK,
  fallbackText = COLOR_FALLBACK_TEXT,
}: {
  label: string;
  value: number | null;
  onChange: (v: number) => void;
  disabled?: boolean;
  description?: string;
  /** The swatch shown while no colour is saved. */
  fallback?: string;
  /** The words beside the swatch while no colour is saved. */
  fallbackText?: string;
}) {
  const hex = colorHex(value, fallback);
  const id = useId();
  return (
    <div className="eos-field">
      <label htmlFor={id}>{label}</label>
      {description && (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      )}
      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <input
          id={id}
          aria-describedby={description ? `${id}-desc` : undefined}
          type="color"
          value={hex}
          disabled={disabled}
          onChange={(e) => onChange(parseInt(e.target.value.replace("#", ""), 16) || 0)}
          style={{ width: 52, height: 34, padding: 2 }}
        />
        <span className="eos-muted">{value == null ? fallbackText : hex}</span>
      </div>
    </div>
  );
}
