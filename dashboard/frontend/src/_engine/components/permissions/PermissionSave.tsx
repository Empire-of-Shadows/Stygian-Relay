/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useCallback, useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { asPermissionDetail } from "../../api/permissions";
import type { PermissionDetail, PermissionIncidentsResponse } from "../../api/permissions";
import { fetchPermissionWarnings } from "../../api/permissionRoutes";
import type { PermissionWarningsResponse } from "../../api/permissionRoutes";
import { useRefusedSave } from "../../hooks/useRefusedSave";
import type { Refusal } from "../../hooks/useRefusedSave";
import { usePermissionIncidents } from "./PermissionIncidents";
import { PermissionProblem } from "./PermissionProblem";
import type { ChannelNames } from "./PermissionProblem";

/*
 * The permission half of a per-section settings page (2026-12-22, promoted from TheCodex's
 * and TheHost's AdminSettingsPage, owner ruling "no drift"): a save refused over the bot's
 * permissions, the warnings of the section shown, and the server's open incidents. The page
 * keeps its own save function, its own success handling and its layout; it calls
 * `refuse` from its save's catch, `afterSave` from its success, and draws
 * `PermissionSaveNotices` where the notices go. Opt-in: nothing changes for a page that
 * does not use it.
 */

/** What a settings save answers that this reads: the warnings it found without refusing. */
export interface SavedWithWarnings {
  permission_warnings?: unknown;
}

/** A refused section save: the rail entry it was made in, the exact patch it sent, and
 *  anything else the page keeps with it (`X`, for example the config section). */
export type SectionSave<S extends string, P extends object, X extends object> = { slug: S; patch: P } & X;

/** The warnings shown under a section, and which section they are for. */
export interface SectionWarnings<S extends string> {
  slug: S;
  detail: PermissionDetail;
}

export interface PermissionSaveOptions<S extends string, P extends object, R> {
  guildId: string;
  /** The rail entry (section) shown now. */
  slug: S;
  /** The permission manifest's features each section shows (incidents, warnings). */
  features: Readonly<Record<S, readonly string[]>>;
  /** The page's draft now, keyed like the patch. A retry is sent only while every key of
   *  the refused patch still holds what was sent. */
  draft: object | null;
  /** The page's own save of one patch (the Grant button sends the refused one again). */
  send: (patch: P) => Promise<R>;
}

export interface PermissionSave<S extends string, P extends object, R, X extends object> {
  guildId: string;
  slug: S;
  features: Readonly<Record<S, readonly string[]>>;
  /** The server's open incidents (`usePermissionIncidents`), and their setter. */
  incidents: PermissionIncidentsResponse | null;
  setIncidents: Dispatch<SetStateAction<PermissionIncidentsResponse | null>>;
  /** Read the incidents again now (B8). `afterSave` already does. */
  refreshIncidents: () => Promise<void>;
  /** The warnings shown under a section, or null. */
  warnings: SectionWarnings<S> | null;
  setWarnings: Dispatch<SetStateAction<SectionWarnings<S> | null>>;
  /** The refused save shown now, or null. */
  problem: Refusal<SectionSave<S, P, X>> | null;
  /** From the save's catch: true (and shown) when the error is a permission refusal;
   *  false for any other error, which the page shows its own way. */
  refuse: (error: unknown, refused: SectionSave<S, P, X>) => boolean;
  /** Show no refused save (a new save starting). */
  clearProblem: () => void;
  /** The Grant button's check for a refused save (see `useRefusedSave`). */
  retryRefusedSave: (problem: Refusal<SectionSave<S, P, X>>) => () => Promise<R>;
  /**
   * From the page's success handling, for every save that went through (a retry
   * included): the save's warnings under its own section, else the section's warnings read
   * again (the save may have switched a feature on or off), and the incidents read again
   * (a save can close them, B8). Only for the section the save was made in, and only while
   * it is still the one shown: a late answer never replaces another section's (B10).
   */
  afterSave: (target: S, result: R) => void;
}

/**
 * The permission state of a per-section settings page (see the file comment).
 *
 * - Warnings: read when a section opens (cleared first; a section naming no feature reads
 *   nothing), replaced by what a save of it answers, re-read by their Grant watch. A
 *   failed read leaves the section as it is: only a note.
 * - A refused save is kept with its exact patch, cleared when the server changes; its
 *   Grant button sends that patch again while the draft still holds it.
 * - Incidents: `usePermissionIncidents(guildId)`.
 */
export function usePermissionSave<
  S extends string,
  P extends object,
  R extends SavedWithWarnings,
  X extends object = Record<never, never>,
>(options: PermissionSaveOptions<S, P, R>): PermissionSave<S, P, R, X> {
  const { guildId, slug, features, draft, send } = options;
  const [incidents, setIncidents, refreshIncidents] = usePermissionIncidents(guildId);
  const [warnings, setWarnings] = useState<SectionWarnings<S> | null>(null);

  /** The section shown now: a warnings answer for another section is dropped (B10). */
  const slugRef = useRef(slug);
  slugRef.current = slug;
  /** The newest draft and features, read by a grant watch that outlives its render. */
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const featuresRef = useRef(features);
  featuresRef.current = features;

  const refused = useRefusedSave<SectionSave<S, P, X>, R>({
    unchanged: (r) => {
      const current = draftRef.current as Record<string, unknown> | null;
      const patch = r.patch as Record<string, unknown>;
      return current !== null && Object.keys(patch).every(
        (key) => JSON.stringify(current[key]) === JSON.stringify(patch[key]),
      );
    },
    send: (r) => send(r.patch),
    same: (a, b) => a.patch === b.patch,
  });
  const clearProblem = refused.clear;

  // Another server: nothing refused there yet.
  useEffect(() => {
    clearProblem();
  }, [guildId, clearProblem]);

  useEffect(() => {
    setWarnings(null);
    const names = featuresRef.current[slug] ?? [];
    if (names.length === 0) return;
    let live = true;
    fetchPermissionWarnings(guildId, names)
      .then((r) => {
        const detail = asPermissionDetail(r.warnings);
        if (live) setWarnings(detail ? { slug, detail } : null);
      })
      // Only a note: a failed read leaves the section as it is.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [guildId, slug]);

  const afterSave = useCallback((target: S, result: R) => {
    const found = asPermissionDetail(result.permission_warnings);
    if (found) {
      if (slugRef.current === target) setWarnings({ slug: target, detail: found });
    } else {
      setWarnings((prev) => (prev && prev.slug === target ? null : prev));
    }
    const names = featuresRef.current[target] ?? [];
    if (names.length > 0) {
      fetchPermissionWarnings(guildId, names)
        .then((r) => {
          const detail = asPermissionDetail(r.warnings);
          // The save's own warnings stay, unless the section has something worse to say
          // (a feature on that the bot cannot do, 2026-12-27).
          if (detail && slugRef.current === target) {
            if (!found || detail.problems.length > 0) setWarnings({ slug: target, detail });
          }
        })
        .catch(() => undefined);
    }
    void refreshIncidents();
  }, [guildId, refreshIncidents]);

  return {
    guildId,
    slug,
    features,
    incidents,
    setIncidents,
    refreshIncidents,
    warnings,
    setWarnings,
    problem: refused.refusal,
    refuse: (error, what) => refused.refuse(error, what) !== null,
    clearProblem,
    retryRefusedSave: refused.retry,
    afterSave,
  };
}

/**
 * The refused save and the warnings of the section shown, each under it through
 * `PermissionProblem` (place it after the section's form). The refused save's Grant
 * button sends the same save again while the section is unchanged, and when it goes
 * through hands the answer to `onSaved` (the page's own success handling, which calls
 * `afterSave`); the warnings' Grant button reads the warnings again until none is left.
 * The warnings are not shown while the section shows a refused save.
 */
export function PermissionSaveNotices<S extends string, P extends object, R, X extends object>({
  save,
  onSaved,
  channelNames,
}: {
  save: PermissionSave<S, P, R, X>;
  onSaved: (refused: SectionSave<S, P, X>, result: R) => void;
  channelNames?: ChannelNames;
}) {
  const { guildId, slug, problem, warnings } = save;
  const refusedHere = problem !== null && problem.slug === slug;
  return (
    <>
      {problem && refusedHere && (
        <PermissionProblem<R>
          key={JSON.stringify(problem.patch)}
          detail={problem.detail}
          guildId={guildId}
          load={save.retryRefusedSave(problem)}
          done={() => true}
          onValue={(result) => {
            const refused = problem;
            save.clearProblem();
            onSaved(refused, result);
          }}
          channelNames={channelNames}
        />
      )}
      {warnings && warnings.slug === slug && !refusedHere && (
        <PermissionProblem<PermissionWarningsResponse>
          detail={warnings.detail}
          guildId={guildId}
          load={() => fetchPermissionWarnings(guildId, save.features[warnings.slug])}
          done={(r) => asPermissionDetail(r.warnings) === null}
          onValue={(r) => {
            const detail = asPermissionDetail(r.warnings);
            const shown = warnings.slug;
            save.setWarnings(detail ? { slug: shown, detail } : null);
          }}
          channelNames={channelNames}
        />
      )}
    </>
  );
}
