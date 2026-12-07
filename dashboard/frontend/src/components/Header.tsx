import { useEffect, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { isRelayStaff, signInUrl, staffPermissions } from "../api/client";
import type { Me } from "../api/types";
import { AppShell } from "../_engine/components/AppShell";

function navClass({ isActive }: { isActive: boolean }) {
  return "nav-button" + (isActive ? " active" : "");
}

/** Stygian Relay header: the shared AppShell wired with relay's brand + nav. */
export function Header({ me }: { me: Me | null }) {
  const { pathname, search } = useLocation();
  // Staff holding any of Stygian-Relay's staff permissions get a Staff link. Asked
  // once per page load (staffPermissions shares one request), and only once
  // somebody is signed in.
  const [isStaff, setIsStaff] = useState(false);
  useEffect(() => {
    if (!me) {
      setIsStaff(false);
      return;
    }
    let alive = true;
    staffPermissions().then((permissions) => {
      if (alive) setIsStaff(isRelayStaff(permissions));
    });
    return () => { alive = false; };
  }, [me]);

  return (
    <AppShell
      user={me}
      brand={
        <Link to={me ? "/me" : "/"} style={{ textDecoration: "none", color: "inherit" }}>
          <h1>
            <img src="/brand/bot-avatar.svg" alt="" />
            <span className="app-header__title-text">Stygian Relay</span>
          </h1>
        </Link>
      }
      nav={me ? (
        <>
          {/* Fleet vocabulary: the member link is "Dashboard" and the admin hub is
              "Manage", the same two words on every bot's header. They used to be
              "Servers" and "Settings", and "Settings" in particular collided with the
              per-server Settings tab further down the page - two links with one name,
              leading to different places. The targets are unchanged. */}
          <NavLink to="/me" end className={navClass}>Dashboard</NavLink>
          {/* Not gated on any permission: relay copies an ordinary member's messages, so
              the switches that stop it have to be reachable by an ordinary member. */}
          <NavLink to="/me/privacy" className={navClass}>Privacy</NavLink>
          {me.can_access_settings_any && (
            <NavLink to="/settings" className={navClass}>Manage</NavLink>
          )}
          {/* Only for Empire of Shadows staff holding a relay.* permission.
              Hiding it is not the gate: the server refuses the staff routes to
              anyone else. */}
          {isStaff && (
            <NavLink to="/staff" className={navClass}>Staff</NavLink>
          )}
        </>
      ) : null}
      loggedOut={
        // Back to the page the visitor was reading (the public /privacy and /terms).
        <a href={signInUrl(pathname + search)} className="cta">Log in with Discord</a>
      }
    />
  );
}
