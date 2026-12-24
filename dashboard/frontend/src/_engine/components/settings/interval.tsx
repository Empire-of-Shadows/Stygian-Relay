/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId } from "react";

/*
 * Interval picker (moved into the engine 2026-12-24 from TheDecree, where it picks how
 * often a quote is posted).
 *
 * A separate field from OptionSelect because single options have to be DISABLED: a
 * server may hold a floor (`minimum`) below which the bot would quietly use a different
 * value, and offering a choice that silently becomes another one is worse than not
 * offering it. Every option whose value is below `minimum` is drawn disabled; with no
 * `minimum` every option can be picked. The values are whole numbers in whatever unit
 * the bot stores (TheDecree: hours), and the field hands back the picked value as a
 * number.
 */

export interface IntervalOption {
  value: number;
  label: string;
}

export function IntervalField({
  label,
  value,
  options,
  minimum,
  onChange,
  description,
}: {
  label: string;
  value: number;
  options: IntervalOption[];
  /** Options below this are drawn disabled. */
  minimum?: number;
  onChange: (v: number) => void;
  description?: string;
}) {
  const id = useId();
  return (
    <div className="eos-field">
      <label htmlFor={id}>{label}</label>
      {description && (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      )}
      <select
        id={id}
        aria-describedby={description ? `${id}-desc` : undefined}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
      >
        {options.map((opt) => {
          const locked = minimum !== undefined && opt.value < minimum;
          return (
            <option key={opt.value} value={opt.value} disabled={locked}>
              {opt.label}
            </option>
          );
        })}
      </select>
    </div>
  );
}
