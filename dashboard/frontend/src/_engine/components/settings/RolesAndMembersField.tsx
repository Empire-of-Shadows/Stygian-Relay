/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { formatError } from "../../api/formatError";
import {
  fetchMemberNames,
  MEMBER_QUERY_MAX,
  MEMBER_QUERY_MIN,
  searchGuildMembers,
  type MemberName,
} from "../../api/memberRoutes";
import type { Role } from "../../api/types";
import { ROLES_UNAVAILABLE, usePickerStatus } from "./fields";

/*
 * Roles and members in one list setting (2026-12-29), drawn like MultiRoleField: the
 * dashboard's half of the admin panel's `mentionable_select`. Roles are ticked, members are
 * searched by name and added. Needs the engine's member routes (`backend/members.py`).
 *
 * Nothing leaves the list without somebody taking it out: a role that is not in `roles` and
 * a member who left the server stay listed, said as such. "Not in this server any more" is
 * only said when Discord said so; when it could not be asked the row says that instead.
 */

/** The value: which picks are roles and which are members, as ids. */
export interface RolesAndMembers {
  roles: string[];
  members: string[];
}

type Known = MemberName | "asking" | "gone" | "unavailable";

/** How long typing has to pause before the search runs. */
const SEARCH_PAUSE_MS = 350;

/** A member's name, with the username when it says something the name does not. */
function memberText(member: MemberName): string {
  const name = member.display_name || member.username || member.id;
  return member.username && member.username !== name ? `${name} (@${member.username})` : name;
}

function storedText(id: string, known: Known | undefined): string {
  if (known === "gone") return `Not in this server any more (${id})`;
  if (known === "unavailable") return `Member ${id} (the name could not be read)`;
  if (known === undefined || known === "asking") return `Member ${id}`;
  return memberText(known);
}

const BOX = {
  maxHeight: 220,
  overflowY: "auto",
  border: "1px solid var(--border, #2a2a2a)",
  borderRadius: 6,
  padding: 8,
  display: "flex",
  flexDirection: "column",
  gap: 4,
} as const;
const ROW = { display: "flex", alignItems: "center", gap: 8 } as const;
const LIST = { ...BOX, listStyle: "none", margin: "0 0 6px" } as const;

export function RolesAndMembersField({
  label,
  description,
  guildId,
  value,
  roles,
  max,
  onChange,
  disabled,
  includeEveryone = false,
}: {
  label: string;
  description?: ReactNode;
  guildId: string;
  value: RolesAndMembers;
  /** The roles offered. Hand over every role of the server, managed ones included
   *  (`discord_cache.guild_roles_all`): these are named here, not handed out. */
  roles: Role[];
  /** The most roles and members together. */
  max: number;
  onChange: (v: RolesAndMembers) => void;
  disabled?: boolean;
  /** Offer @everyone, whose role id is the server's id. */
  includeEveryone?: boolean;
}) {
  const id = useId();
  const { rolesFailed } = usePickerStatus();
  const [people, setPeople] = useState<Record<string, Known>>({});
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<MemberName[]>([]);
  const [status, setStatus] = useState("");
  const [round, setRound] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const searches = useRef(0);
  const asked = useRef(new Set<string>());

  const count = value.roles.length + value.members.length;
  const full = count >= max;
  const members = value.members.join(",");

  // Who the stored members are: asked once per id, and again on "Try again".
  useEffect(() => {
    const key = (member: string) => `${guildId}:${member}`;
    const wanted = members.split(",").filter((m) => m && !asked.current.has(key(m)));
    if (!wanted.length) return;
    wanted.forEach((m) => asked.current.add(key(m)));
    setPeople((now) => ({ ...now, ...Object.fromEntries(wanted.map((m) => [key(m), "asking"])) }));
    void fetchMemberNames(guildId, wanted).then((answer) => {
      const told: Record<string, Known> = {};
      answer.unavailable.forEach((m) => (told[key(m)] = "unavailable"));
      answer.gone.forEach((m) => (told[key(m)] = "gone"));
      answer.members.forEach((m) => (told[key(m.id)] = m));
      // A name the search gave meanwhile stays: a late "no answer" knows less.
      setPeople((now) => {
        const next = { ...now };
        for (const [k, t] of Object.entries(told)) {
          if (t !== "unavailable" || typeof next[k] !== "object") next[k] = t;
        }
        return next;
      });
    });
  }, [guildId, members, round]);

  const nameOf = (member: string): Known | undefined => people[`${guildId}:${member}`];
  const unread = value.members.filter((m) => nameOf(m) === "unavailable");
  const readAgain = () => {
    unread.forEach((m) => asked.current.delete(`${guildId}:${m}`));
    setRound((n) => n + 1);
    input.current?.focus();
  };

  const run = async (text: string) => {
    const mine = ++searches.current;
    setStatus("Searching...");
    let answer: MemberName[] = [];
    let said: string;
    try {
      answer = await searchGuildMembers(guildId, text);
      said = answer.length === 0 ? "Nobody found by that name."
        : `${answer.length} ${answer.length === 1 ? "member" : "members"} found.`;
    } catch (e) {
      said = formatError(e, "The search did not work. Try again in a moment.");
    }
    if (mine !== searches.current) return; // the text changed while this one was out
    setFound(answer);
    setStatus(said);
  };

  // The search follows the typing, once it pauses. Any change drops what an older one says.
  const text = query.trim();
  useEffect(() => {
    searches.current += 1;
    setFound([]);
    setStatus("");
    if (text.length < MEMBER_QUERY_MIN || disabled) return;
    const timer = setTimeout(() => void run(text), SEARCH_PAUSE_MS);
    return () => {
      clearTimeout(timer);
      searches.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, guildId, disabled]);

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") e.preventDefault(); // never submits a form around the field
    if (e.key === "Escape" && query) {
      e.stopPropagation();
      setQuery("");
    }
  };

  const toggleRole = (role: string) => {
    if (value.roles.includes(role)) {
      onChange({ ...value, roles: value.roles.filter((r) => r !== role) });
    } else if (!full) {
      onChange({ ...value, roles: [...value.roles, role] });
    }
  };
  // The pressed button goes away with its row, so the focus moves to the search box.
  const add = (member: MemberName) => {
    if (full || value.members.includes(member.id)) return;
    asked.current.add(`${guildId}:${member.id}`);
    setPeople((now) => ({ ...now, [`${guildId}:${member.id}`]: member }));
    onChange({ ...value, members: [...value.members, member.id] });
    setQuery("");
    input.current?.focus();
  };
  const remove = (member: string) => {
    onChange({ ...value, members: value.members.filter((m) => m !== member) });
    input.current?.focus();
  };

  const listed = [
    ...(includeEveryone ? [{ id: guildId, name: "@everyone" }] : []),
    ...[...roles].filter((r) => r.id !== guildId).sort((a, b) => b.position - a.position),
  ];
  const known = new Set(listed.map((r) => r.id));
  const rows = [
    ...value.roles
      .filter((r) => !known.has(r))
      .map((r) => ({ id: r, name: r === guildId ? "@everyone" : roles.length ? `Unknown role (${r})` : `Listed role (${r})` })),
    ...listed,
  ];

  return (
    <div className="eos-field" role="group" aria-labelledby={`${id}-label`}
      aria-describedby={description ? `${id}-desc` : undefined}>
      <label id={`${id}-label`}>{label}</label>
      {description ? (
        <p id={`${id}-desc`} className="eos-muted" style={{ marginTop: 0, marginBottom: 6 }}>
          {description}
        </p>
      ) : null}
      <p id={`${id}-roles`} className="eos-muted" style={{ margin: "0 0 4px" }}>Roles</p>
      <div role="group" aria-labelledby={`${id}-label ${id}-roles`} style={BOX}>
        {roles.length === 0 && (
          <p className="eos-muted" style={{ margin: 0 }}>
            {rolesFailed ? ROLES_UNAVAILABLE : "No roles available."}
          </p>
        )}
        {rows.map((role) => {
          const checked = value.roles.includes(role.id);
          const off = disabled || (!checked && full);
          return (
            <label
              key={role.id}
              style={{ ...ROW, cursor: off ? "not-allowed" : "pointer", opacity: off ? 0.5 : 1 }}
            >
              <input type="checkbox" checked={checked} disabled={off} onChange={() => toggleRole(role.id)} />
              <span>{role.name}</span>
            </label>
          );
        })}
      </div>
      <p id={`${id}-members`} className="eos-muted" style={{ margin: "10px 0 4px" }}>Members</p>
      {value.members.length > 0 && (
        <ul aria-labelledby={`${id}-label ${id}-members`} style={LIST}>
          {value.members.map((member) => {
            const name = storedText(member, nameOf(member));
            return (
              <li key={member} style={{ ...ROW, justifyContent: "space-between" }}>
                <span>{name}</span>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={disabled}
                  aria-label={`Remove ${name}`}
                  onClick={() => remove(member)}
                >
                  Remove
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {unread.length > 0 && !disabled && (
        <button type="button" className="btn btn-secondary" onClick={readAgain}>
          Read the names again
        </button>
      )}
      <label htmlFor={`${id}-search`}>Add a member</label>
      <input
        ref={input}
        id={`${id}-search`}
        type="text"
        autoComplete="off"
        value={query}
        maxLength={MEMBER_QUERY_MAX}
        placeholder="Type the start of a name"
        disabled={disabled}
        aria-describedby={`${id}-status ${id}-count`}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={onKey}
      />
      <p id={`${id}-status`} role="status" className="eos-muted" style={{ margin: "6px 0 0" }}>
        {status}
      </p>
      {found.length > 0 && (
        <ul aria-label="Members found" style={{ ...LIST, marginTop: 6 }}>
          {found.map((member) => {
            const there = value.members.includes(member.id);
            return (
              <li key={member.id} style={{ ...ROW, justifyContent: "space-between" }}>
                <span>{memberText(member)}</span>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={disabled || there || full}
                  aria-label={there ? `${memberText(member)} is already listed` : `Add ${memberText(member)}`}
                  onClick={() => add(member)}
                >
                  {there ? "Listed" : "Add"}
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <p id={`${id}-count`} className="eos-muted" style={{ marginTop: 6, marginBottom: 0 }}>
        {count} selected / {max} max{full ? ". Take one out to add another." : ""}
      </p>
    </div>
  );
}
