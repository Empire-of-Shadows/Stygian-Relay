import { useState } from "react";

/**
 * A server's icon from a ready-made URL, with the same letter fallback (and the
 * same `serverpick__icon` box) as the engine's GuildIcon, which takes a hash.
 * The staff API sends a URL, or null when no icon is known.
 */
export default function ServerIcon({ url, name }: { url: string | null; name: string }) {
  const [broken, setBroken] = useState(false);
  const letter = name.trim().charAt(0).toUpperCase() || "?";
  return (
    <span className="serverpick__icon" aria-hidden="true">
      {!url || broken ? (
        letter
      ) : (
        <img src={url} alt="" loading="lazy" onError={() => setBroken(true)} />
      )}
    </span>
  );
}

/** What a server is called on screen: its name, or its id when no name is known. */
export function serverLabel(name: string | null | undefined, guildId: string): string {
  return name && name.trim() ? name : `Server ${guildId}`;
}
