import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { StaffItem } from "../../api/types";
import { formatCount } from "../../_engine/format";
import { SectionUnavailable, Tile } from "../../_engine/components/overview/Tile";

/*
 * "Needs attention": the responsibilities this staff member holds, and only
 * those. Each item comes from the server's registry (services/staff.py), so the
 * next kind of staff work is one more entry there, not a new page here.
 *
 * An item can carry its work inline through `inline`, keyed by item id; any
 * other item links to where it is handled. The tile is the most prominent thing
 * on the page while something is waiting, and calm when nothing is.
 */

/** "/staff#item" -> "item", the anchor an inline block sits under. */
function anchorOf(path: string): string | undefined {
  const at = path.indexOf("#");
  return at >= 0 ? path.slice(at + 1) || undefined : undefined;
}

interface NeedsAttentionProps {
  /** Null while the summary loads or when it could not be loaded. */
  items: StaffItem[] | null;
  failed: boolean;
  /** A live count per item id that replaces the summary's (an inline list's length). */
  liveCounts?: Record<string, number | null | undefined>;
  /** Inline work per item id. */
  inline?: Record<string, ReactNode>;
}

export default function NeedsAttention({ items, failed, liveCounts, inline }: NeedsAttentionProps) {
  if (failed || items === null) {
    return (
      <Tile span={12} title="Needs attention" quiet>
        {failed ? (
          <SectionUnavailable what="Your responsibilities" />
        ) : (
          <div className="skeleton-card" role="status" aria-busy="true">
            <span className="visually-hidden">Loading what needs attention...</span>
          </div>
        )}
      </Tile>
    );
  }

  const counted = items.map((item) => {
    const live = liveCounts?.[item.id];
    return { item, count: live === undefined ? item.count : live };
  });
  const waiting = counted.reduce((sum, { count }) => sum + (count ?? 0), 0);
  const anyUnknown = counted.some(({ count }) => count === null);

  return (
    <Tile
      span={12}
      title="Needs attention"
      live={waiting > 0}
      accent={waiting > 0 ? "var(--eos-warning)" : undefined}
      chips={
        waiting > 0 ? (
          <span className="ov-chip ov-chip--warn">{formatCount(waiting)} waiting</span>
        ) : anyUnknown ? (
          <span className="ov-chip">Not known yet</span>
        ) : (
          <span className="ov-chip ov-chip--good">Nothing waiting</span>
        )
      }
    >
      <div className="staff-items">
        {counted.map(({ item, count }) => (
          <section
            className="staff-item"
            key={item.id}
            id={anchorOf(item.path)}
            aria-labelledby={`staff-item-${item.id}`}
          >
            <div className="staff-item__head">
              <h3 className="staff-item__title" id={`staff-item-${item.id}`}>
                {item.label}
              </h3>
              {/* With one item the tile's own chip already says this count, so it
                  is shown once, never twice in adjacent lines. */}
              {counted.length > 1 && (
                <span className={count ? "ov-chip ov-chip--warn" : "ov-chip"}>
                  {count === null ? "not known yet" : `${formatCount(count)} waiting`}
                </span>
              )}
              {!inline?.[item.id] && (
                <Link className="ov-link staff-item__open" to={item.path}>
                  Open
                </Link>
              )}
            </div>
            {inline?.[item.id] ?? null}
          </section>
        ))}
      </div>
    </Tile>
  );
}
