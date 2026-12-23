/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import type { ReactNode } from "react";
import { GRANT_LINK_SENTENCE, GRANT_URL_PREFIX } from "../../api/permissions";
import type { PermissionDetail, PermissionProblemItem } from "../../api/permissions";
import { forgetGuildCache } from "../../api/permissionRoutes";
import { WatchedLink } from "../overview/WatchedLink";
import "../styles/PermissionProblem.css";

/** Channel id -> channel name (without the "#"), for `<#id>` in a text. */
export type ChannelNames = Readonly<Record<string, string>>;

/** Shown for a `<#id>` whose name the page does not know (a deleted or hidden channel). */
export const UNKNOWN_CHANNEL = "#unknown-channel";

type Piece =
  | { kind: "text"; text: string; bold: boolean }
  | { kind: "channel"; id: string; bold: boolean }
  | { kind: "br" };

// A backslash before ASCII punctuation shows the character as typed (Discord's escape,
// what the server's escape_markdown writes before a "*" or "_" in a role name).
const ESCAPABLE = /[!-\/:-@\[-`{-~]/;
const CHANNEL_MENTION = /^<#(\d{1,25})>/;

/** One paragraph's text as plain pieces: `**` toggles bold, `<#id>` is a channel. */
function parseParagraph(text: string): Piece[] {
  const pieces: Piece[] = [];
  let buffer = "";
  let bold = false;
  const flush = () => {
    if (buffer) pieces.push({ kind: "text", text: buffer, bold });
    buffer = "";
  };
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\\" && i + 1 < text.length && ESCAPABLE.test(text[i + 1])) {
      buffer += text[i + 1];
      i += 2;
    } else if (ch === "*" && text[i + 1] === "*") {
      flush();
      bold = !bold;
      i += 2;
    } else if (ch === "<" && CHANNEL_MENTION.test(text.slice(i))) {
      const match = CHANNEL_MENTION.exec(text.slice(i));
      flush();
      if (match) {
        pieces.push({ kind: "channel", id: match[1], bold });
        i += match[0].length;
      }
    } else if (ch === "\n") {
      flush();
      pieces.push({ kind: "br" });
      i += 1;
    } else {
      buffer += ch;
      i += 1;
    }
  }
  flush();
  return pieces;
}

/**
 * A server text as React elements, never as HTML: paragraphs on blank lines, line breaks
 * kept, `**bold**`, and `<#id>` as the channel's name from `channelNames` (else
 * `#unknown-channel`). Everything else, `<img ...>` included, is shown as typed.
 */
export function PermissionText({ text, channelNames }: { text: string; channelNames?: ChannelNames }) {
  const paragraphs = text.split(/\n{2,}/).filter((p) => p.length > 0);
  return (
    <>
      {paragraphs.map((paragraph, p) => (
        <p key={p} className="eos-permission-text">
          {parseParagraph(paragraph).map((piece, n): ReactNode => {
            if (piece.kind === "br") return <br key={n} />;
            let content: ReactNode;
            if (piece.kind === "channel") {
              const name = channelNames && Object.prototype.hasOwnProperty.call(channelNames, piece.id)
                ? channelNames[piece.id]
                : undefined;
              content = (
                <span className="eos-permission-text__channel" data-channel-id={piece.id}>
                  {name ? `#${name}` : UNKNOWN_CHANNEL}
                </span>
              );
            } else {
              content = piece.text;
            }
            return piece.bold ? <strong key={n}>{content}</strong> : <span key={n}>{content}</span>;
          })}
        </p>
      ))}
    </>
  );
}

function Items({ items, channelNames }: { items: PermissionProblemItem[]; channelNames?: ChannelNames }) {
  return (
    <>
      {items.map((item, n) => (
        <div key={n} className="eos-permission-problem__item" data-setting={item.setting ?? undefined}>
          {item.label ? <strong className="eos-permission-problem__label">{item.label}</strong> : null}
          <PermissionText text={item.text} channelNames={channelNames} />
        </div>
      ))}
    </>
  );
}

interface PermissionProblemProps<T> {
  /** The 422 detail (`permissionDetail(error)`), or `incidentsDetail(...)` for open incidents. */
  detail: PermissionDetail;
  /** The server the detail is about: the Grant button forgets its cached roles before each check. */
  guildId: string;
  /** What to check after the grant, for example re-running the save validation. */
  load: () => Promise<T>;
  /** True once the grant has landed (the check passes). */
  done: (value: T) => boolean;
  /** Receives each answer of `load` (for example a state setter). */
  onValue?: (value: T) => void;
  /** Overrides the engine forget-cache route (tests, or a dashboard mounting it elsewhere). */
  forget?: () => Promise<unknown>;
  /** Channel names for `<#id>` mentions in the texts. */
  channelNames?: ChannelNames;
  className?: string;
  /** The notice's id, for a control that names it with `aria-describedby` (round E3). */
  id?: string;
  /** How the problems are announced: "alert" (the default, a refused save) or "status"
   *  (round E3: a note that arrives with the page, read politely). */
  announce?: "alert" | "status";
}

/**
 * Shows what the bot is missing, in the server's own words: the problems as a danger
 * notice, the warnings as a warning notice, and, when the detail carries Discord's grant
 * link, the Grant permissions button. The button opens the link in a new tab and watches
 * for the grant (`WatchedLink`: the server's cache is forgotten, then `load` runs, every
 * 5 s for up to 2 minutes, until `done`).
 *
 * Text is built as elements, never set as HTML, so a role or channel name is always shown
 * as typed. Opt-in (2026-12-20): nothing changes for a page that does not use it.
 */
export function PermissionProblem<T>({
  detail,
  guildId,
  load,
  done,
  onValue,
  forget,
  channelNames,
  className,
  id,
  announce = "alert",
}: PermissionProblemProps<T>) {
  const grantUrl =
    typeof detail.grant_url === "string" && detail.grant_url.startsWith(GRANT_URL_PREFIX)
      ? detail.grant_url
      : null;
  const forgetNow = forget ?? (() => forgetGuildCache(guildId));
  return (
    <div id={id} className={className ? `eos-permission-problem ${className}` : "eos-permission-problem"}>
      {detail.problems.length > 0 ? (
        <div className="alert danger eos-permission-problem__problems" role={announce}
             aria-live={announce === "status" ? "polite" : undefined}>
          {detail.message ? <PermissionText text={detail.message} channelNames={channelNames} /> : null}
          <Items items={detail.problems} channelNames={channelNames} />
        </div>
      ) : null}
      {detail.warnings.length > 0 ? (
        <div className="alert warning eos-permission-problem__warnings" role="status">
          {detail.problems.length === 0 && detail.message ? (
            <PermissionText text={detail.message} channelNames={channelNames} />
          ) : null}
          <Items items={detail.warnings} channelNames={channelNames} />
        </div>
      ) : null}
      {grantUrl ? (
        <div className="eos-permission-problem__grant">
          <p className="eos-permission-problem__grant-sentence">{GRANT_LINK_SENTENCE}</p>
          <WatchedLink<T>
            className="btn btn-primary eos-permission-problem__grant-button"
            href={grantUrl}
            load={load}
            done={done}
            onValue={onValue}
            forget={forgetNow}
          >
            Grant permissions
          </WatchedLink>
        </div>
      ) : null}
    </div>
  );
}
