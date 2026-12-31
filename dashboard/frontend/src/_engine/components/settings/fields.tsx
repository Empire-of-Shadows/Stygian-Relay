/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { createContext, useContext, useId, type ReactNode } from "react";
import type { Channel, Role } from "../../api/types";
import { CreateEntityControl } from "./create";
import { creatableKinds } from "./names";
import { NOT_SET } from "./options";

/*
 * Field renderers for the admin settings form.
 *
 * These are the same renderers the page has always used - they were lifted out
 * of AdminSettingsPage so the page file can be about layout and navigation.
 * Behaviour is unchanged apart from one addition: when the Discord channel or
 * role list could not be fetched, the picker says so instead of quietly showing
 * an empty dropdown that reads as "this server has no channels".
 */

// ---------------------------------------------------------------------------
// Picker availability
// ---------------------------------------------------------------------------

export interface PickerStatus {
  /** True when the channel list request failed, so `channels` is empty by accident. */
  channelsFailed: boolean;
  /** True when the role list request failed, so `roles` is empty by accident. */
  rolesFailed: boolean;
}

const PickerStatusContext = createContext<PickerStatus>({
  channelsFailed: false,
  rolesFailed: false,
});

export function PickerStatusProvider({
  value,
  children,
}: {
  value: PickerStatus;
  children: ReactNode;
}) {
  return (
    <PickerStatusContext.Provider value={value}>{children}</PickerStatusContext.Provider>
  );
}

/**
 * Read the picker availability flags from inside the provider.
 *
 * The engine's own fields read the context directly; this exists so a BOT-owned
 * field component can too, instead of having the two booleans prop-drilled down
 * to it from the page that already put them in the context. Purely additive - the
 * context keeps its defaults, so a component used outside a provider still sees
 * "nothing failed" rather than throwing, which is the right answer for a page
 * that never had pickers to fail.
 *
 * Bots unwind their prop-drilling onto this at their own turn; nothing is
 * required to adopt it.
 */
export function usePickerStatus(): PickerStatus {
  return useContext(PickerStatusContext);
}

const CHANNELS_UNAVAILABLE =
  "The channel list could not be loaded, so there is nothing to choose from here. Whatever is already saved stays as it is. Reload the page to try again.";

export const ROLES_UNAVAILABLE =
  "The role list could not be loaded, so there is nothing to choose from here. Whatever is already saved stays as it is. Reload the page to try again.";

function FieldNote({ text, id }: { text: string; id?: string }) {
  return (
    <p id={id} className="eos-muted" style={{ marginTop: 6, marginBottom: 0 }}>
      {text}
    </p>
  );
}

/*
 * Field names for screen readers (added 2026-12-23). Every field's visible name is
 * tied to what it names, with no change to the markup's shape: a field with one
 * control puts `htmlFor` on its label and the same `useId()` id on the control; a
 * field that is a list of checkboxes gives its label an id and marks the box that
 * already wraps the list `role="group"` with `aria-labelledby`. The description,
 * the error and the note drawn with a control are tied to it by
 * `aria-describedby`. A new field must do the same.
 *
 * A description may be a node as well as a string (round J1, 2026-12-24), so a page can
 * pass the settings layout's shared text drawn as elements (`describeLayoutText` in
 * `LayoutText.tsx`, which gives undefined for an empty text so nothing is drawn or tied).
 * A string draws exactly as before.
 *
 * An option may carry one line saying what the choice does (round J2, 2026-12-25, opt-in:
 * a list of [value, label] pairs draws exactly as before). `OptionSelect` draws the picked
 * option's line under the select, `MultiOptionField` each option's under its checkbox, and
 * each is tied to its control by `aria-describedby`, outside the label so the control's
 * name stays the option's name.
 */

/** A fixed list's entry: the stored value, its label, and optionally what it does. */
export type FieldOption<V extends string | number> = [V, string, string?];

/** The ids of the texts that describe a control, space-separated; undefined when
 *  none of them is drawn, so no attribute points at nothing. */
function describedBy(...ids: (string | false | null | undefined)[]): string | undefined {
  const drawn = ids.filter((x): x is string => !!x);
  return drawn.length > 0 ? drawn.join(" ") : undefined;
}

/*
 * Required-field errors (added 2026-11-20, opt-in). A field given `error` draws
 * its control with a red border and the message under it in red, so a switched-on
 * feature that is missing what it needs is obvious before Save is pressed. The
 * page decides what is required and blocks the save; the field only shows it.
 */
function fieldClass(error?: string | null): string {
  return error ? "eos-field eos-field--invalid" : "eos-field";
}

function FieldError({ text, id }: { text?: string | null; id?: string }) {
  if (!text) return null;
  return <p id={id} className="eos-field__error">{text}</p>;
}

// ---------------------------------------------------------------------------
// Layout helpers
// ---------------------------------------------------------------------------

/** One bordered block inside the settings column, with an optional sub-head. */
export function Fieldset({
  title,
  children,
}: {
  title?: string;
  children: ReactNode;
}) {
  return (
    <section className="fieldset">
      {title && <h2 className="fieldset__h">{title}</h2>}
      {children}
    </section>
  );
}

/** A row of fields. Two up by default; `full` gives one full-width column. */
export function FRow({ full, children }: { full?: boolean; children: ReactNode }) {
  return <div className={full ? "frow frow--1" : "frow"}>{children}</div>;
}

// ---------------------------------------------------------------------------
// Field renderers
// ---------------------------------------------------------------------------

export function ChannelField({
  label,
  value,
  channels,
  onChange,
  disabled,
  filterType,
  channelTypes,
  description,
  error,
  allowCreate = true,
}: {
  label: string;
  value: string | null;
  channels: Channel[];
  onChange: (v: string | null) => void;
  disabled?: boolean;
  filterType?: number;
  /** The channel types this setting accepts, when it takes more than one.
   *  Wins over filterType. Also decides what the Create button can make. */
  channelTypes?: number[];
  description?: ReactNode;
  /** Shown in red under the picker, which gets a red border. */
  error?: string | null;
  /** Inside an EntityCreatorProvider, set false to hide the Create button. */
  allowCreate?: boolean;
}) {
  const { channelsFailed } = useContext(PickerStatusContext);
  const types = channelTypes ?? (filterType !== undefined ? [filterType] : undefined);
  const options = types !== undefined
    ? channels.filter((c) => types.includes(c.type))
    : channels;
  const note = channelsFailed
    ? CHANNELS_UNAVAILABLE
    : options.length === 0
      ? "No channels this setting can use were found in this server."
      : null;
  const id = useId();
  return (
    <div className={fieldClass(error)}>
      <label htmlFor={id}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <select
        id={id}
        value={value ?? ""}
        disabled={disabled || channelsFailed}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(
          description ? `${id}-desc` : undefined,
          error && `${id}-err`,
          note && `${id}-note`,
        )}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">{NOT_SET}</option>
        {channelsFailed && value && <option value={value}>Already set</option>}
        {options.map((c) => (
          <option key={c.id} value={c.id}>
            #{c.name}
          </option>
        ))}
      </select>
      <FieldError text={error} id={`${id}-err`} />
      {note && <FieldNote text={note} id={`${id}-note`} />}
      {allowCreate && !disabled && !channelsFailed && (
        <CreateEntityControl
          target="channel"
          kinds={creatableKinds(types)}
          onCreated={(id) => onChange(id)}
        />
      )}
    </div>
  );
}

export function RoleField({
  label,
  value,
  roles,
  onChange,
  disabled,
  description,
  error,
  allowCreate = true,
}: {
  label: string;
  value: string | null;
  roles: Role[];
  onChange: (v: string | null) => void;
  disabled?: boolean;
  description?: ReactNode;
  /** Shown in red under the picker, which gets a red border. */
  error?: string | null;
  /** Inside an EntityCreatorProvider, set false to hide the Create button. */
  allowCreate?: boolean;
}) {
  const { rolesFailed } = useContext(PickerStatusContext);
  const sorted = [...roles].sort((a, b) => b.position - a.position);
  const note = rolesFailed
    ? ROLES_UNAVAILABLE
    : sorted.length === 0
      ? "No roles were found in this server."
      : null;
  const id = useId();
  return (
    <div className={fieldClass(error)}>
      <label htmlFor={id}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <select
        id={id}
        value={value ?? ""}
        disabled={disabled || rolesFailed}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(
          description ? `${id}-desc` : undefined,
          error && `${id}-err`,
          note && `${id}-note`,
        )}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">{NOT_SET}</option>
        {rolesFailed && value && <option value={value}>Already set</option>}
        {sorted.map((r) => (
          <option key={r.id} value={r.id}>
            {r.name}
          </option>
        ))}
      </select>
      <FieldError text={error} id={`${id}-err`} />
      {note && <FieldNote text={note} id={`${id}-note`} />}
      {allowCreate && !disabled && !rolesFailed && (
        <CreateEntityControl target="role" onCreated={(id) => onChange(id)} />
      )}
    </div>
  );
}

export function MultiRoleField({
  label,
  description,
  value,
  roles,
  max,
  onChange,
  disabled,
  allowCreate = true,
}: {
  label: string;
  description?: ReactNode;
  value: string[];
  roles: Role[];
  max?: number;
  onChange: (v: string[]) => void;
  disabled?: boolean;
  /** Inside an EntityCreatorProvider, set false to hide the Create button. */
  allowCreate?: boolean;
}) {
  const { rolesFailed } = useContext(PickerStatusContext);
  const selected = new Set(value);
  const sorted = [...roles].sort((a, b) => b.position - a.position);
  const limitReached = max !== undefined && selected.size >= max;
  const toggle = (id: string) => {
    if (disabled) return;
    const next = new Set(selected);
    if (next.has(id)) {
      next.delete(id);
    } else {
      if (max !== undefined && next.size >= max) return;
      next.add(id);
    }
    onChange(sorted.filter((r) => next.has(r.id)).map((r) => r.id));
  };
  const id = useId();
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
        aria-describedby={describedBy(description ? `${id}-desc` : undefined)}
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
        {sorted.length === 0 && (
          <p className="eos-muted" style={{ margin: 0 }}>
            {rolesFailed ? ROLES_UNAVAILABLE : "No roles available."}
          </p>
        )}
        {sorted.map((r) => {
          const checked = selected.has(r.id);
          const lockedByCap = !checked && limitReached;
          const rowDisabled = disabled || lockedByCap;
          return (
            <label
              key={r.id}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                cursor: rowDisabled ? "not-allowed" : "pointer",
                opacity: rowDisabled ? 0.5 : 1,
              }}
            >
              <input
                type="checkbox"
                checked={checked}
                disabled={rowDisabled}
                onChange={() => toggle(r.id)}
              />
              <span>{r.name}</span>
            </label>
          );
        })}
      </div>
      <p className="eos-muted" style={{ marginTop: 6, marginBottom: 0 }}>
        {selected.size} selected{max !== undefined ? ` / ${max} max` : ""}
      </p>
      {allowCreate && !disabled && !rolesFailed && !limitReached && (
        <CreateEntityControl
          target="role"
          onCreated={(id) => onChange([...value.filter((v) => v !== id), id])}
        />
      )}
    </div>
  );
}

/**
 * Checkbox list over a fixed option list, producing an array setting.
 *
 * The array-valued sibling of OptionSelect. MultiRoleField is the same shape
 * over Discord roles; this one takes the static [value, label] pairs the rest
 * of the settings form already uses, and keeps the declared option order rather
 * than the order the boxes were ticked, so the saved list is stable.
 */
export function MultiOptionField<V extends string>({
  label,
  description,
  value,
  options,
  onChange,
  disabled,
  requireOne,
}: {
  label: string;
  description?: ReactNode;
  value: V[];
  options: FieldOption<V>[];
  onChange: (v: V[]) => void;
  disabled?: boolean;
  requireOne?: boolean;
}) {
  const selected = new Set(value);
  const toggle = (v: V) => {
    if (disabled) return;
    // With requireOne, the last remaining choice cannot be unticked. An empty
    // list is not a meaningful setting here - the bot falls back to its default
    // rather than posting everything - so the picker never offers that state.
    if (requireOne && selected.has(v) && selected.size <= 1) return;
    const next = new Set(selected);
    if (next.has(v)) {
      next.delete(v);
    } else {
      next.add(v);
    }
    onChange(options.map(([optValue]) => optValue).filter((o) => next.has(o)));
  };
  const id = useId();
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
        aria-describedby={describedBy(description ? `${id}-desc` : undefined)}
        style={{
          border: "1px solid var(--border, #2a2a2a)",
          borderRadius: 6,
          padding: 8,
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
        {options.map(([optValue, optLabel, optText], i) => {
          const textId = `${id}-opt${i}`;
          const row = (
            <label
              key={String(optValue)}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                cursor: disabled ? "not-allowed" : "pointer",
                opacity: disabled ? 0.5 : 1,
              }}
            >
              <input
                type="checkbox"
                checked={selected.has(optValue)}
                disabled={disabled}
                aria-describedby={optText ? textId : undefined}
                onChange={() => toggle(optValue)}
              />
              <span>{optLabel}</span>
            </label>
          );
          if (!optText) return row;
          return (
            <div key={String(optValue)}>
              {row}
              <p id={textId} className="eos-muted" style={{ margin: "2px 0 0 24px" }}>
                {optText}
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function OptionSelect<V extends string | number>({
  label,
  value,
  options,
  onChange,
  disabled,
  description,
}: {
  label: string;
  value: V;
  options: FieldOption<V>[];
  onChange: (v: V) => void;
  disabled?: boolean;
  description?: ReactNode;
}) {
  const id = useId();
  const picked = options.find(([v]) => String(v) === String(value))?.[2];
  return (
    <div className="eos-field">
      <label htmlFor={id}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <select
        id={id}
        value={String(value)}
        disabled={disabled}
        aria-describedby={describedBy(description ? `${id}-desc` : undefined, picked && `${id}-opt`)}
        onChange={(e) => {
          const raw = e.target.value;
          const sample = options[0]?.[0];
          if (typeof sample === "number") {
            onChange(Number(raw) as V);
          } else {
            onChange(raw as V);
          }
        }}
      >
        {options.map(([v, optLabel]) => (
          <option key={String(v)} value={String(v)}>
            {optLabel}
          </option>
        ))}
      </select>
      {picked ? <FieldNote text={picked} id={`${id}-opt`} /> : null}
    </div>
  );
}

export function ToggleField({
  label,
  value,
  onChange,
  disabled,
  description,
  describedBy,
}: {
  label: string;
  value: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  description?: ReactNode;
  /** The id of the element that says why the switch is held back (round E3,
   *  `aria-describedby`). Absent: nothing is added. */
  describedBy?: string;
}) {
  return (
    <div className="eos-field">
      <label className="eos-toggle">
        <input
          type="checkbox"
          checked={!!value}
          disabled={disabled}
          aria-describedby={describedBy || undefined}
          onChange={(e) => onChange(e.target.checked)}
        />
        <span>{label}</span>
      </label>
      {description ? (
        <p className="eos-muted" style={{ marginTop: 4, marginBottom: 0 }}>
          {description}
        </p>
      ) : null}
    </div>
  );
}

export function TextField({
  label,
  value,
  onChange,
  disabled,
  description,
  placeholder,
  maxLength,
  error,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
  description?: ReactNode;
  placeholder?: string;
  maxLength?: number;
  /** Shown in red under the input, which gets a red border. */
  error?: string | null;
}) {
  const id = useId();
  return (
    <div className={fieldClass(error)}>
      <label htmlFor={id}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <input
        id={id}
        type="text"
        value={value}
        disabled={disabled}
        placeholder={placeholder}
        maxLength={maxLength}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(description ? `${id}-desc` : undefined, error && `${id}-err`)}
        onChange={(e) => onChange(e.target.value)}
      />
      <FieldError text={error} id={`${id}-err`} />
    </div>
  );
}

export function TextareaField({
  label,
  value,
  onChange,
  disabled,
  description,
  placeholder,
  maxLength,
  rows = 4,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
  description?: ReactNode;
  placeholder?: string;
  maxLength?: number;
  rows?: number;
}) {
  const id = useId();
  return (
    <div className="eos-field">
      <label htmlFor={id}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <textarea
        id={id}
        aria-describedby={describedBy(description ? `${id}-desc` : undefined)}
        value={value}
        rows={rows}
        disabled={disabled}
        placeholder={placeholder}
        maxLength={maxLength}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  );
}
