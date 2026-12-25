/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
/**
 * A layout description, drawn as React elements (round J1, 2026-12-24).
 *
 * The settings layout's descriptions (`LayoutNode.description` and `.extra`) are written
 * once, in the small Discord markdown the admin panel draws, and shown by the panel and the
 * dashboard alike (owner ruling 2026-12-23). This draws that markup and nothing else:
 *
 * - a `code` span between backticks as `<code>`, its inside always literal (a `**` there stays
 *   two stars), and `**bold**` outside code spans as `<strong>` (a bold span may hold code);
 * - a blank line as a paragraph break, a single newline as a line break;
 * - everything else, markup-looking text such as `<b>` or `<script>` included, as plain text.
 *
 * Elements only: never HTML, never React's raw-HTML prop. One paragraph is drawn as bare
 * inline content (a plain string draws exactly as `{text}` did, so it can sit inside the
 * `<p>` a field already draws); several are each a block `<span>`, never a `<p>`, for the
 * same reason. Empty text draws nothing.
 */

import { Fragment, type ReactNode } from "react";

/**
 * Code first, then bold, as Discord reads them: a code span keeps everything inside it literal
 * (a `**` there is never bold), and bold is matched only on the text outside code spans, so a
 * bold span may hold whole code spans but never begins or ends inside one. A span never
 * crosses a line.
 */
const CODE = /`([^`\n]+)`/g;
const BOLD = /\*\*([^\n]+?)\*\*/g;

interface CodeSpan {
  start: number;
  end: number;
  text: string;
}

/** The text of `line` from `from` to `to`, with the code spans that lie inside it drawn as
 *  `<code>`. Every span lies wholly inside or wholly outside such a range. */
function withCode(line: string, from: number, to: number, spans: CodeSpan[], key: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = from;
  let n = 0;
  for (const s of spans) {
    if (s.start < from || s.end > to) continue;
    if (s.start > last) out.push(line.slice(last, s.start));
    out.push(<code key={`${key}c${n++}`}>{s.text}</code>);
    last = s.end;
  }
  if (last < to) out.push(line.slice(last, to));
  return out;
}

/** One line's inline markup: code spans, and bold spans (which may hold code spans). */
export function inlineMarkup(line: string, key = "t"): ReactNode[] {
  const spans: CodeSpan[] = [];
  for (const m of line.matchAll(CODE)) {
    const at = m.index ?? 0;
    spans.push({ start: at, end: at + m[0].length, text: m[1] });
  }
  // Bold is looked for with every code span blanked out (same length, no `*`), so a `**`
  // inside code can neither open nor close it.
  let masked = line;
  for (const s of spans) {
    masked = masked.slice(0, s.start) + " ".repeat(s.end - s.start) + masked.slice(s.end);
  }
  const out: ReactNode[] = [];
  let last = 0;
  let n = 0;
  for (const m of masked.matchAll(BOLD)) {
    const at = m.index ?? 0;
    const end = at + m[0].length;
    if (at > last) out.push(...withCode(line, last, at, spans, `${key}p${n}`));
    out.push(<strong key={`${key}b${n}`}>{withCode(line, at + 2, end - 2, spans, `${key}b${n}`)}</strong>);
    n += 1;
    last = end;
  }
  if (last < line.length) out.push(...withCode(line, last, line.length, spans, `${key}p${n}`));
  return out;
}

function paragraph(text: string, key: string): ReactNode[] {
  const lines = text.split("\n");
  const out: ReactNode[] = [];
  lines.forEach((line, i) => {
    if (i > 0) out.push(<br key={`${key}br${i}`} />);
    out.push(<Fragment key={`${key}l${i}`}>{inlineMarkup(line, `${key}l${i}`)}</Fragment>);
  });
  return out;
}

/** The paragraphs of a text: split at each blank line (spaces on it allowed), empty ones dropped. */
export function layoutParagraphs(text: string): string[] {
  return text
    .replace(/\r\n?/g, "\n")
    .split(/\n[ \t]*\n/)
    .map((p) => p.replace(/^\n+|\n+$/g, ""))
    .filter((p) => p.trim() !== "");
}

export interface LayoutTextProps {
  /** The layout's text (a description or an extra); empty draws nothing. */
  text: string | null | undefined;
  /** Class of each paragraph's block when there are several. */
  paragraphClassName?: string;
}

export function LayoutText({ text, paragraphClassName }: LayoutTextProps) {
  const paragraphs = layoutParagraphs(text ?? "");
  if (paragraphs.length === 0) return null;
  if (paragraphs.length === 1) return <>{paragraph(paragraphs[0], "p0")}</>;
  return (
    <>
      {paragraphs.map((p, i) => (
        <span
          key={`p${i}`}
          className={paragraphClassName ?? "eos-layout-text__para"}
          style={{ display: "block", marginTop: i === 0 ? 0 : "0.5em" }}
        >
          {paragraph(p, `p${i}`)}
        </span>
      ))}
    </>
  );
}

/** A field's `description` prop for a layout text: the drawn text, or undefined when there is
 *  none (so a field draws no empty description and ties nothing to it). */
export function describeLayoutText(text: string | null | undefined): ReactNode | undefined {
  return layoutParagraphs(text ?? "").length > 0 ? <LayoutText text={text} /> : undefined;
}

/** The description and the dashboard's extra as one text (a blank line between), as the
 *  backend's `described(path, "dashboard")` joins them. */
export function joinLayoutText(description: string | null | undefined, extra: string | null | undefined): string {
  return [description ?? "", extra ?? ""].filter((t) => t !== "").join("\n\n");
}
