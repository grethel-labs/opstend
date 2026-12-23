import { Choice, Switch } from "../elements";
import { useCan, useT } from "../lib";
import type { UpdateOptions, UpdateRule } from "./types";

export function useRuleWords(): Record<UpdateRule, string> {
  const t = useT();
  return {
    autonomous: t("Fully automatic with Zorec"), automatic: t("Fixes by themselves, newer versions after asking"),
    ask: t("Always ask"), off: t("Do not offer by itself"),
  };
}

/** The update rule with the switches that belong to *autonomous*. Used per application and for the fleet.
 * `id` is what the parts are called below. */
export function UpdateRuleChoice({ id, rule, options, onChange, disabled, note }: {
  id: string; rule: UpdateRule; options: UpdateOptions; disabled?: boolean; note?: string | null;
  onChange: (rule: UpdateRule, options: UpdateOptions) => void;
}) {
  const t = useT();
  const isAdmin = useCan("admin");
  const words = useRuleWords();
  const off = disabled ? t("Looking …") : false;
  const option = (key: "majors" | "wider_rights" | "marked_fixes", name: string, help?: string, only?: string | false) => (
    <Switch id={`${id}/${key}`} name={name} field={key} on={options[key] ?? false} disabled={only || off}
      onChange={(on) => onChange(rule, { ...options, [key]: on })}>
      <span><b>{name}</b>{help && <span className="small muted">{help}</span>}</span>
    </Switch>
  );
  return (
    <div className="stack" data-testid="update-rule">
      <Choice id={`${id}/rule`} name={t("Install updates")} field="update-policy" value={rule} disabled={off}
        onChange={(value) => onChange(value as UpdateRule, options)}
        options={(["autonomous", "automatic", "ask", "off"] as const).map((value) => ({ value, name: words[value] }))} />
      {rule === "autonomous" && (
        <div className="stack small rule-options">
          <p className="muted">{t("Zorec checks every new version on a copy for function and security, adapts the adapter if needed and plans the takeover into the maintenance window.")}</p>
          {option("majors", t("Also new major versions"))}
          {option("wider_rights", t("Also when it may do more"), isAdmin ? t("Without this, a version that may reach or do more waits for one approval, with the report attached.") : t("Only an administrator can switch this on."), !isAdmin && t("Only an administrator can switch this on."))}
          {option("marked_fixes", t("Also fixes with a marked line in their notes"), t("Without this, a fix waits for you when a keyword such as “migration” marks a line in its release notes. That is safer but brings false alarms, for example for “Fixed a failed migration”. With it, such lines are only shown, and a step by hand can be missed. Only a signed-in person can switch it on, not an AI."))}
        </div>
      )}
      {note && <div className="banner small">{note}</div>}
    </div>
  );
}
