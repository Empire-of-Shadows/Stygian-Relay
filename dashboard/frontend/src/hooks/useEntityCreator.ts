import { useCallback, useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { api } from "../api/client";
import type { Channel, Role } from "../api/types";
import type { CreateAbilities, EntityCreator } from "../_engine/components/settings/create";

/**
 * The Create buttons' creator for one page: what the bot may create in this server, and the
 * two calls. A created role or channel joins the page's list at once and the field selects it;
 * nothing is saved until the page is.
 */
export function usePageCreator(
  guildId: string | undefined,
  setChannels: Dispatch<SetStateAction<Channel[]>>,
  setRoles: Dispatch<SetStateAction<Role[]>>,
): EntityCreator {
  const [abilities, setAbilities] = useState<CreateAbilities | null>(null);
  const [abilitiesFailed, setAbilitiesFailed] = useState(false);

  useEffect(() => {
    setAbilities(null);
    setAbilitiesFailed(false);
    if (!guildId) return;
    let gone = false;
    api.createAbilities(guildId)
      .then((a) => { if (!gone) setAbilities(a); })
      .catch(() => { if (!gone) setAbilitiesFailed(true); });
    return () => { gone = true; };
  }, [guildId]);

  // The server's own limits moved with the new role or channel, so ask again.
  const refresh = useCallback(() => {
    if (guildId) api.createAbilities(guildId).then(setAbilities).catch(() => {});
  }, [guildId]);

  return {
    botName: "Stygian Relay",
    abilities,
    abilitiesFailed,
    createRole: async (name) => {
      const role = await api.createRole(guildId!, name);
      setRoles((prev) => (prev.some((r) => r.id === role.id) ? prev : [...prev, role]));
      refresh();
      return role;
    },
    createChannel: async (name, kind, parentId) => {
      const channel = await api.createChannel(guildId!, name, kind, parentId);
      setChannels((prev) => (prev.some((c) => c.id === channel.id) ? prev : [...prev, channel]));
      refresh();
      return channel;
    },
  };
}
