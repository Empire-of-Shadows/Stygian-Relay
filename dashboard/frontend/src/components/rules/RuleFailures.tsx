import { combinedGrantUrl, incidentsDetail } from "../../_engine/api/permissions";
import type { PermissionDetail, PermissionIncidentsResponse } from "../../_engine/api/permissions";
import { fetchPermissionIncidents } from "../../_engine/api/permissionRoutes";
import { PermissionProblem } from "../../_engine/components/permissions/PermissionProblem";
import type { ChannelNames } from "../../_engine/components/permissions/PermissionProblem";

/** What Discord refused the bot for ONE rule, on either side of it, or null when nothing is
 *  open. The grant link asks only for what this rule lacks. */
export function ruleFailure(
  response: PermissionIncidentsResponse | null,
  ruleId: string,
): PermissionDetail | null {
  const incidents = (response?.incidents ?? []).filter((i) => i.target === ruleId);
  const detail = incidentsDetail({
    incidents,
    grant_url: combinedGrantUrl(incidents.map((i) => (i.fixable_by_grant ? i.grant_url : null))),
  });
  if (!detail) return null;
  // The bot reads the source back only for a link's preview, so that side alone stops no copy.
  const linksOnly = incidents.every((i) => i.feature === "forwarding_source");
  return {
    ...detail,
    message: linksOnly
      ? "This rule may copy links without their preview: the bot is missing a permission."
      : "This rule stopped working: the bot is missing a permission.",
  };
}

/** One rule's open failures with the Grant permissions button when a grant fixes them.
 *  Draws nothing for a rule that works. */
export function RuleFailures({
  guildId,
  ruleId,
  incidents,
  onIncidents,
  channelNames,
}: {
  guildId: string;
  ruleId: string;
  incidents: PermissionIncidentsResponse | null;
  onIncidents: (next: PermissionIncidentsResponse | null) => void;
  channelNames?: ChannelNames;
}) {
  const detail = ruleFailure(incidents, ruleId);
  if (!detail) return null;
  return (
    <PermissionProblem<PermissionIncidentsResponse>
      detail={detail}
      guildId={guildId}
      announce="status"
      load={() => fetchPermissionIncidents(guildId)}
      // The record closes when the next copy works, so the button also stops once Discord
      // says nothing is left to grant.
      done={(next) => !ruleFailure(next, ruleId)?.grant_url}
      onValue={onIncidents}
      channelNames={channelNames}
    />
  );
}
