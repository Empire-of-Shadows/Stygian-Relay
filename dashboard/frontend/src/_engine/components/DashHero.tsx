/* VENDORED from dashboard_engine/ - DO NOT EDIT HERE.
   Edit the master at EmpireSystems/dashboard_engine/ and run:
     python EmpireSystems/tools/sync_dashboard_engine.py
   Drift is enforced by:
     python EmpireSystems/tools/sync_dashboard_engine.py --check */
import type { ReactNode } from "react";

export interface DashHeroProps {
  eyebrow: string;
  title: string;
  sub?: ReactNode;
  sigil?: string;
  actions?: ReactNode;
  className?: string;
}

/**
 * Shared dashboard hero banner. One invariant size and spacing across every
 * bot and every page so nothing moves when navigating between views.
 */
export function DashHero({
  eyebrow,
  title,
  sub,
  sigil = "/brand/bot-avatar.svg",
  actions,
  className,
}: DashHeroProps) {
  return (
    <section className={className ? `dash-hero ${className}` : "dash-hero"}>
      <div className="dash-hero__orb" />
      <img className="dash-hero__sigil" src={sigil} alt="" />
      <div className="dash-hero__copy">
        <span className="dash-hero__eyebrow">{eyebrow}</span>
        <h1 className="dash-hero__title">{title}</h1>
        {sub ? <p className="dash-hero__sub">{sub}</p> : null}
      </div>
      {actions ? <div className="dash-hero__strip">{actions}</div> : null}
    </section>
  );
}
