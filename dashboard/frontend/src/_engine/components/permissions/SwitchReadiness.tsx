/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useId } from "react";
import type { ReactNode } from "react";
import {
  lockedText,
  reductionLabel,
  switchBlocked,
  switchReady,
  switchUnchecked,
} from "../../api/permissions";
import type { SwitchReadinessResponse } from "../../api/permissions";
import { ToggleField } from "../settings/fields";
import { PermissionProblem } from "./PermissionProblem";
import type { ChannelNames } from "./PermissionProblem";

interface ReadySwitchProps {
  /** The manifest switch path the toggle saves (`new_members.auto_kick`). */
  path: string;
  label: string;
  value: boolean;
  /** The value as SAVED (round E3, 2026-12-22). A switch on in the saved settings or in
   *  the draft is never greyed out, so one unticked by mistake can be ticked back. */
  storedValue?: boolean;
  onChange: (value: boolean) => void;
  description?: string;
  /** Disabled for a reason of the page's own (a lock, a missing server tag). */
  disabled?: boolean;
  /** The page's readiness answer (`useSwitchReadiness`). Null: nothing is greyed out. */
  readiness: SwitchReadinessResponse | null;
  guildId: string;
  /** Read the readiness again: what the Grant permissions button checks after a grant. */
  reload: () => Promise<SwitchReadinessResponse>;
  /** Receives each answer the Grant watch reads, so the page unlocks the moment it lands. */
  onReadiness: (value: SwitchReadinessResponse) => void;
  channelNames?: ChannelNames;
}

/**
 * A switch that knows, before anyone touches it, whether the bot can honour it (round E1,
 * 2026-12-22, owner ruling). While it is OFF and the bot lacks what it needs, it is greyed
 * out with the problems in the panel's words and the Grant permissions button beside it
 * (`PermissionProblem`); after a grant the readiness is read again until it passes, and the
 * switch unlocks. A switch that is ON (saved or in the draft, `storedValue`) is never
 * greyed out by this, so it can always be switched off and back on. The settings save
 * keeps its own refusal as the backstop.
 *
 * Round E3 (2026-12-22): the note names the saved setting that causes it when there is
 * one; a check that could not run never greys the switch out and says so instead; the
 * note is linked to the switch (`aria-describedby`) and announced politely (it arrives
 * with the page, it is not an error the admin just caused).
 */
export function ReadySwitch({
  path,
  label,
  value,
  storedValue,
  onChange,
  description,
  disabled,
  readiness,
  guildId,
  reload,
  onReadiness,
  channelNames,
}: ReadySwitchProps) {
  const noteId = useId();
  const on = !!value || !!storedValue;
  const blocked = switchBlocked(readiness, path, on);
  const unchecked = blocked ? null : switchUnchecked(readiness, path, on);
  const note = blocked ?? unchecked;
  const showNote = note !== null && !disabled;
  return (
    <div className="eos-ready-switch" data-switch-path={path} data-blocked={blocked ? "true" : undefined}
         data-unchecked={unchecked ? "true" : undefined}>
      <ToggleField
        label={label}
        value={value}
        onChange={onChange}
        description={description}
        disabled={!!disabled || blocked !== null}
        describedBy={showNote ? noteId : undefined}
      />
      {showNote ? (
        <PermissionProblem
          id={noteId}
          detail={note}
          guildId={guildId}
          load={reload}
          done={(answer) => switchReady(answer, path)}
          onValue={onReadiness}
          channelNames={channelNames}
          className="eos-ready-switch__problem"
          announce="status"
        />
      ) : null}
    </div>
  );
}

/** A way out of a locked section (round E3): a setting that can still be reduced. */
export interface LockedReduction {
  /** The setting as the admin knows it ("Auto-Kick New Accounts"). */
  label: string;
  /** "switch_off" for a sub-switch saved on, "clear" for a picker or text that is set. */
  action: "switch_off" | "clear";
  /** Applies the reduction to the page's draft (the admin still saves). */
  onReduce: () => void;
}

interface LockedSettingsProps {
  /** True while the feature's master switch is off (in the page's draft). */
  locked: boolean;
  /** The master switch as the admin knows it ("New Members Processing"). */
  label: string;
  /** Round E3 ("no dead ends"): the settings inside that can still be switched off or
   *  cleared while locked, one button each, outside the disabled controls. Only what is
   *  on or set in the draft belongs here. */
  reductions?: LockedReduction[];
  /** Round F2 (2026-12-23, opt-in): while locked, draw nothing at all, not the lock line,
   *  not the reductions. Absent or false: drawn as before. */
  hides?: boolean;
  children: ReactNode;
}

/**
 * A feature's settings, unchangeable while the feature is off (round E1, 2026-12-22, owner
 * ruling "to edit a feature's settings, that feature needs to be on first"): every control
 * inside is disabled by the browser (a disabled `fieldset`), under one plain line saying to
 * switch the feature on first. Reading is untouched. The save refuses the same change
 * server-side (the manifest's `SettingsLock`). Unlocked, the children render as they are.
 *
 * Round E3 (2026-12-22, "no dead ends"): a lock never refuses a reduction, so each setting
 * in `reductions` gets a button above the disabled controls ("Switch Auto-Kick New
 * Accounts off", "Clear Greeting Channel"). That is how a server whose saved setting keeps
 * the master switch from going on gets out without first switching it on.
 *
 * Round F2 (2026-12-23, owner rulings "until settings are enabled, hide their settings"
 * and "a saved setting should never prevent enabling of a feature"), opt-in through
 * `hides`: while locked the section draws nothing, so the page shows only the feature's
 * switch; switching it on draws every child as before. Nothing saved can keep that switch
 * from going on (the manifest's `saved_never_blocks`), so no way out is needed while it
 * is off: a setting that needs attention is shown on the page once the feature is on. The
 * save's refusals do not change.
 */
export function LockedSettings({ locked, label, reductions, hides, children }: LockedSettingsProps) {
  if (!locked) return <>{children}</>;
  if (hides) return null;
  const ways = reductions ?? [];
  return (
    <div className="eos-locked-settings__wrap">
      {ways.length > 0 ? (
        <div className="eos-locked-settings__reductions" data-reductions="true">
          {ways.map((way) => (
            <button
              key={`${way.action}:${way.label}`}
              type="button"
              className="btn btn-secondary eos-locked-settings__reduce"
              onClick={way.onReduce}
            >
              {reductionLabel(way.label, way.action)}
            </button>
          ))}
        </div>
      ) : null}
      <fieldset disabled className="eos-locked-settings" data-locked="true">
        <p className="eos-muted eos-locked-settings__line" role="note">
          {lockedText(label)}
        </p>
        {children}
      </fieldset>
    </div>
  );
}
