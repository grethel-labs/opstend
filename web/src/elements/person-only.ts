// What only a person may do (docs/design-element-system.md, section 4): Zorec never triggers
// it, not even as a preview. In doubt an action goes on this list. An action is recognised by
// its name or by the changing call behind it.
import type { ActionSpec } from "./types";
import { t } from "./words";

type Rule = { names: string[]; calls: RegExp; reason: string };

const RULES: Rule[] = [
  {
    names: ["approve", "reject"],
    calls: /\/(approve|reject)$|^POST \/api\/(jobs\/[^/]+\/[^/]+|jobs\/start|approval-links\/[^/]+|zorec\/run)$/,
    reason: t("Only you can approve or reject this."),
  },
  {
    names: ["reveal", "type-secret"],
    calls: /\/reveal$|^POST \/api\/secrets\/(shares|apps(\/[^/]+\/(secret-id|values|values\/remove))?|grants(\/remove)?|rights)$|^DELETE \/api\/secrets\/apps\/[^/]+$|^PUT \/api\/secrets\/external$|^POST \/api\/(directory\/admin-password|disaster\/kit|guests\/[^/]+\/screen)$/,
    reason: t("Only you can see, type or hand out a secret."),
  },
  {
    names: ["sign-in", "sign-out", "set-password", "second-factor"],
    calls: /^(POST|DELETE) \/api\/session$|^(POST|PUT) \/api\/account\/|^POST \/api\/(setup|onboarding\/(linux|proxmox|connect|command))(\/|$)|^POST \/api\/guests\/[^/]+\/adopt$|\/api\/storage\/locations(\/[^/]+(\/sign-in)?)?$/,
    reason: t("Only you can sign in, sign out or type a password."),
  },
  {
    names: ["give-role", "take-role", "create-user", "remove-user", "create-token", "remove-token"],
    calls: /^(POST|PUT|DELETE) \/api\/(users|tokens|ai-keys|people|cluster\/tokens|identity\/oidc)(\/|$)|^POST \/api\/directory\/account$/,
    reason: t("Only you can change people, their roles and their keys."),
  },
  {
    names: [],
    calls: /^POST \/api\/subscriptions\/agreements\/[^/]+(\/withdraw|\/remove-value)?$/,
    reason: t("Only you can say whether your entry may be used."),
  },
  {
    names: ["confirm-access"],
    calls: /^POST \/api\/proxmox\/firewall\/[^/]+\/jobs\/[^/]+\/confirm$/,
    reason: t("Only you can say that you still get in."),
  },
  {
    names: [],
    calls: /^POST \/api\/proxmox\/firewall\/[^/]+\/jobs\/[^/]+\/seen$/,
    reason: t("Only you can say that you have seen this."),
  },
  {
    names: ["unseal", "replace-data-key", "switch-emergency"],
    calls: /^(POST|PUT) \/api\/(secrets\/unseal(-mode)?|data-key\/replace|emergency\/switch|island\/apps\/[^/]+\/[^/]+)$/,
    reason: t("Only you can unseal the secret store, replace its key or switch the emergency mode."),
  },
  {
    names: [],
    calls: /^POST \/api\/zorec\/share-typed$/,
    reason: t("Only you can change what Zorec's model may read."),
  },
];

const GENERAL = t("Only you can do this.");

/** Whether a changing call ("POST /api/jobs/{}/approve") is for a person only. */
export const personCall = (call: string) => RULES.some((rule) => rule.calls.test(call));

/** Why Zorec may not do it, as a sentence; null when he may. */
export function personOnly(action: Pick<ActionSpec, "name" | "by" | "call">): string | null {
  const rule = RULES.find((r) => r.names.includes(action.name) || (action.call !== undefined && r.calls.test(action.call)));
  return rule?.reason ?? (action.by === "person" ? GENERAL : null);
}
