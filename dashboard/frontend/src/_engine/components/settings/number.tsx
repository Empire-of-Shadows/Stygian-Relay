/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId, type CSSProperties } from "react";

/*
 * Number boxes for the settings forms (moved into the engine 2026-12-24, owner ruling
 * 2026-12-23: one implementation instead of a copy per bot).
 *
 * Until then TheDecree (posting hour and minute), Stygian-Relay (message lengths) and
 * EcomRebuild (every amount, rate, level and multiplier) each drew their own, and each
 * read a typed box differently. How the box is read is therefore an option, and every
 * call site passes the reading it had, so nothing changes for anyone:
 *
 *   integer      absent: the number as typed. "round": Math.round, the box stepping by
 *                1 (EcomRebuild's whole numbers). "trunc": Math.trunc, the fraction
 *                dropped (Stygian-Relay).
 *   clamp        true: the result is kept inside min..max, and a box that reads as no
 *                number at all becomes min (Stygian-Relay). Absent: min and max are only
 *                the browser's own limits on the box.
 *   emptyClears  true: an empty box (or one that reads as no number) hands back null,
 *                and null shows an empty box (TheDecree: the hour is not set). Absent: an
 *                empty box reads as 0, then rounded or clamped like any other number,
 *                and a value that is not a number shows 0.
 *   step         the box's step attribute; absent, "round" and "trunc" step by 1 and the
 *                plain reading draws none (the browser's own default, also 1).
 *
 * NumberControl is the bare box, for an editor row with no label of its own (the row
 * names it with `ariaLabel`). NumberField is the labelled field, in one of two layouts:
 *
 *   "stacked"    (default) the engine's field shape: a <div class="eos-field"> with its
 *                <label htmlFor> above, the description under the label, then the box.
 *   "wrapped"    EcomRebuild's shape: a <label class="eos-field"> wrapping a caption, the
 *                box and the help text under it, so the page looks exactly as before. The
 *                box is named by the caption alone (aria-labelledby) and described by the
 *                help, so a screen reader does not read the help as part of the name.
 *
 * `description` is drawn above the box, `help` under it (EcomRebuild's hint style), and
 * either is tied to the box by aria-describedby only while it is drawn.
 */

export type NumberRounding = "round" | "trunc";

/** How a typed box is read; see the comment at the top of this file. */
export interface NumberReading {
  integer?: NumberRounding;
  clamp?: boolean;
  emptyClears?: boolean;
  min?: number;
  max?: number;
}

/** The value a box's text stands for, by `reading`. null only with `emptyClears`. */
export function readNumberBox(raw: string, reading: NumberReading): number | null {
  const { integer, clamp, emptyClears, min, max } = reading;
  if (emptyClears && raw === "") return null;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) {
    if (emptyClears) return null;
    return clamp && min !== undefined ? min : 0;
  }
  let n = integer === "round" ? Math.round(parsed) : integer === "trunc" ? Math.trunc(parsed) : parsed;
  if (clamp) {
    // The floor first, then the ceiling: the order Stygian-Relay's box used.
    if (min !== undefined) n = Math.max(min, n);
    if (max !== undefined) n = Math.min(max, n);
  }
  return n;
}

/** What a box shows for a stored value. */
function shownValue(value: number | null | undefined, emptyClears: boolean | undefined): number | "" {
  if (value == null || !Number.isFinite(value)) return emptyClears ? "" : 0;
  return value;
}

/** The ids of the texts drawn with a control, space-separated; undefined when none is. */
function describedBy(...ids: (string | false | null | undefined)[]): string | undefined {
  const drawn = ids.filter((x): x is string => !!x);
  return drawn.length > 0 ? drawn.join(" ") : undefined;
}

/** A box that may be emptied hands back null; any other box always hands back a number. */
type NumberValue =
  | { emptyClears: true; value: number | null; onChange: (v: number | null) => void }
  | { emptyClears?: false; value: number; onChange: (v: number) => void };

interface NumberOptions {
  min?: number;
  max?: number;
  step?: number;
  integer?: NumberRounding;
  clamp?: boolean;
  disabled?: boolean;
}

export type NumberControlProps = NumberValue & NumberOptions & {
  /** The box's name when nothing else names it (an editor row). */
  ariaLabel?: string;
  /** Set by NumberField; a bare box needs none of these. */
  id?: string;
  labelledBy?: string;
  describedBy?: string;
};

export function NumberControl(props: NumberControlProps) {
  const { min, max, step, integer, clamp, disabled, emptyClears } = props;
  const onChange = props.onChange as (v: number | null) => void;
  return (
    <input
      id={props.id}
      type="number"
      aria-label={props.ariaLabel}
      aria-labelledby={props.labelledBy}
      aria-describedby={props.describedBy}
      value={shownValue(props.value, emptyClears)}
      disabled={disabled}
      min={min}
      max={max}
      step={step ?? (integer ? 1 : undefined)}
      onChange={(e) => onChange(readNumberBox(e.target.value, { integer, clamp, emptyClears, min, max }))}
    />
  );
}

/** EcomRebuild's hint under a control, kept exactly as it was drawn. */
const HELP_STYLE: CSSProperties = {
  display: "block",
  marginTop: 6,
  fontSize: 12,
  lineHeight: 1.4,
};

export type NumberFieldProps = NumberValue & NumberOptions & {
  label: string;
  /** Drawn under the label, above the box. */
  description?: string;
  /** Drawn under the box. */
  help?: string;
  /** "stacked" (default) or "wrapped"; see the comment at the top of this file. */
  layout?: "stacked" | "wrapped";
};

export function NumberField(props: NumberFieldProps) {
  const { label, description, help, layout = "stacked", ...control } = props;
  const id = useId();
  const descId = description ? `${id}-desc` : undefined;
  const helpId = help ? `${id}-help` : undefined;
  const helpText = help && (
    <span id={helpId} className="eos-muted" style={HELP_STYLE}>
      {help}
    </span>
  );
  const descText = description && (
    <p id={descId} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
      {description}
    </p>
  );

  if (layout === "wrapped") {
    return (
      <label className="eos-field">
        <span id={`${id}-label`} className="eos-field__caption">{label}</span>
        {descText}
        <NumberControl
          {...(control as NumberControlProps)}
          id={id}
          labelledBy={`${id}-label`}
          describedBy={describedBy(descId, helpId)}
        />
        {helpText}
      </label>
    );
  }
  return (
    <div className="eos-field">
      <label htmlFor={id}>{label}</label>
      {descText}
      <NumberControl
        {...(control as NumberControlProps)}
        id={id}
        describedBy={describedBy(descId, helpId)}
      />
      {helpText}
    </div>
  );
}
