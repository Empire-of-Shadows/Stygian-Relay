/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { apiFetch } from "./http";

/**
 * The two member routes behind `RolesAndMembersField` (2026-12-29, opt-in: a bot whose
 * `app.py` includes the engine's `make_members_router`, `backend/members.py`).
 */

/** One member as the server answers them. */
export interface MemberName {
  id: string;
  display_name: string;
  username: string;
}

/** What Discord says about stored ids: each id is in exactly one of the three. */
export interface MemberNames {
  members: MemberName[];
  /** No member of this server. */
  gone: string[];
  /** Discord gave no answer about them, which says nothing about the member. */
  unavailable: string[];
}

/** The shortest and longest text the server searches for, once trimmed. */
export const MEMBER_QUERY_MIN = 2;
export const MEMBER_QUERY_MAX = 32;
/** The most ids one `fetchMemberNames` request carries. */
const NAMES_PER_REQUEST = 25;

/** Members whose username or nickname starts with `query`; an empty list means nobody.
 *  Throws (an `ApiError` 502) when Discord could not be asked. */
export async function searchGuildMembers(guildId: string, query: string): Promise<MemberName[]> {
  const answer = await apiFetch<{ members: MemberName[] }>(
    `/api/guilds/${encodeURIComponent(guildId)}/members/search?q=${encodeURIComponent(query)}`,
  );
  return answer.members;
}

/** Who these ids are, in requests of at most 25. A request that fails makes its ids
 *  `unavailable`; it never throws and never calls anybody gone. */
export async function fetchMemberNames(guildId: string, ids: string[]): Promise<MemberNames> {
  const all: MemberNames = { members: [], gone: [], unavailable: [] };
  for (let i = 0; i < ids.length; i += NAMES_PER_REQUEST) {
    const part = ids.slice(i, i + NAMES_PER_REQUEST);
    try {
      const answer = await apiFetch<MemberNames>(
        `/api/guilds/${encodeURIComponent(guildId)}/members/names?ids=${encodeURIComponent(part.join(","))}`,
      );
      all.members.push(...answer.members);
      all.gone.push(...answer.gone);
      all.unavailable.push(...answer.unavailable);
    } catch {
      all.unavailable.push(...part);
    }
  }
  return all;
}
