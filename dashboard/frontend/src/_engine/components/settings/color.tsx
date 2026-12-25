/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId, type CSSProperties } from "react";

/*
 * Colour picker (moved into the engine 2026-12-24 from TheDecree, where it sets the
 * accent colour of every posted quote).
 *
 * The colour is stored as an integer (0xRRGGBB, the way Discord takes an embed colour)
 * and edited as a hex swatch. While nothing is saved (null) the swatch shows `fallback`
 * and the text beside it says `fallbackText`; once a colour is saved the text is its hex
 * code. Picking a colour always hands back an integer, never null: 0 is black.
 *
 * ColorControl is the bare swatch (added 2026-12-24, owner ruling 2026-12-24, when
 * TheCodex's two raw embed-builder colour inputs moved in), for a row with no label of its
 * own: it is named by `ariaLabel`, or by a label wrapping it. ColorField is the labelled
 * field and draws its swatch through ColorControl, so the engine holds one colour input.
 * The swatch reads its value one of two ways:
 *
 *   integer  (default) the integer colour above: null shows `fallback`, a pick hands back
 *            an integer.
 *   hex      true: the value is a "#rrggbb" string (TheCodex stores its accent colours
 *            so), shown as it is, and a pick hands back the browser's string untouched.
 *
 * `style` is the swatch's own style (ColorField's 52 by 34 box, TheCodex's 28 by 28 bare
 * swatch); absent, the input draws no style attribute.
 */

export const COLOR_FALLBACK = "#5865f2";
export const COLOR_FALLBACK_TEXT = "Default colour";

/** "#rrggbb" for a stored colour; `fallback` while none is stored. */
export function colorHex(value: number | null, fallback: string = COLOR_FALLBACK): string {
  return value == null ? fallback : `#${(value & 0xffffff).toString(16).padStart(6, "0")}`;
}

/** A hex swatch hands back the string; an integer swatch hands back the integer. */
type ColorValue =
  | { hex: true; value: string; onChange: (v: string) => void; fallback?: never }
  | {
      hex?: false;
      value: number | null;
      onChange: (v: number) => void;
      /** The swatch shown while no colour is saved. */
      fallback?: string;
    };

export type ColorControlProps = ColorValue & {
  disabled?: boolean;
  /** The swatch's name when nothing else names it. */
  ariaLabel?: string;
  style?: CSSProperties;
  /** Set by ColorField; a bare swatch needs none of these. */
  id?: string;
  describedBy?: string;
};

export function ColorControl(props: ColorControlProps) {
  let shown: string;
  let picked: (raw: string) => void;
  if (props.hex) {
    const onChange = props.onChange;
    shown = props.value;
    picked = (raw) => onChange(raw);
  } else {
    const onChange = props.onChange;
    shown = colorHex(props.value, props.fallback);
    picked = (raw) => onChange(parseInt(raw.replace("#", ""), 16) || 0);
  }
  return (
    <input
      id={props.id}
      aria-label={props.ariaLabel}
      aria-describedby={props.describedBy}
      type="color"
      value={shown}
      disabled={props.disabled}
      onChange={(e) => picked(e.target.value)}
      style={props.style}
    />
  );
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
        <ColorControl
          id={id}
          describedBy={description ? `${id}-desc` : undefined}
          value={value}
          fallback={fallback}
          disabled={disabled}
          onChange={onChange}
          style={{ width: 52, height: 34, padding: 2 }}
        />
        <span className="eos-muted">{value == null ? fallbackText : hex}</span>
      </div>
    </div>
  );
}
