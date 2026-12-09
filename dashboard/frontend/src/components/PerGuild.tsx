import { Fragment, type ReactNode } from "react";
import { useParams } from "react-router-dom";

/**
 * One server's page, mounted fresh whenever the server in the address changes.
 *
 * The header's server picker moves from /settings/guilds/A/<page> straight to
 * /settings/guilds/B/<page> (and /me/guilds/A/<page> to /me/guilds/B/<page>).
 * That is the same route, so react-router renders the same element in the same
 * place and React keeps the page mounted with server A's state: A's values on
 * screen while B loads, A's draft left behind when B fails to load, and A's
 * slower response landing after B's. A save from any of those would write A's
 * values to B.
 *
 * Keying the page on the guild id makes React unmount A's page and mount a new
 * one for B, so nothing of A survives the switch, and a response still in
 * flight for A resolves into a component that no longer exists.
 *
 * The key is the guild id and nothing else. Moving around inside one server
 * (the settings rail's `?s=`, an audit-log filter) keeps the same key, so a page
 * keeps the state it deliberately holds across those moves.
 */
export function PerGuild({ children }: { children: ReactNode }) {
  const { guildId } = useParams();
  return <Fragment key={guildId ?? ""}>{children}</Fragment>;
}
