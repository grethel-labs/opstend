import { useCan, useT } from "../lib";
import type { UpdateOptions, UpdateRule } from "./types";

/** The update rule with the two switches that belong to *autonomous*. Used per application and for the fleet. */
export function UpdateRuleChoice({ rule, options, onChange, disabled, note }: {
  rule: UpdateRule; options: UpdateOptions; disabled?: boolean; note?: string | null;
  onChange: (rule: UpdateRule, options: UpdateOptions) => void;
}) {
  const t = useT();
  const isAdmin = useCan("admin");
  return (
    <div className="stack" data-testid="update-rule">
      <label className="row small">{t("Install updates")}
        <select name="update-policy" className="field" style={{ width: "auto" }} value={rule} disabled={disabled} onChange={(e) => onChange(e.target.value as UpdateRule, options)}>
          <option value="autonomous">{t("Fully automatic with Zorec")}</option>
          <option value="automatic">{t("Fixes by themselves, newer versions after asking")}</option>
          <option value="ask">{t("Always ask")}</option>
          <option value="off">{t("Do not offer by itself")}</option>
        </select>
      </label>
      {rule === "autonomous" && (
        <div className="stack small">
          <p className="muted">{t("Zorec checks every new version on a copy for function and security, adapts the adapter if needed and plans the takeover into the maintenance window.")}</p>
          <label className="choice"><input type="checkbox" name="majors" checked={options.majors} disabled={disabled} onChange={(e) => onChange(rule, { ...options, majors: e.target.checked })} />
            <span><b>{t("Also new major versions")}</b></span></label>
          <label className="choice"><input type="checkbox" name="wider_rights" checked={options.wider_rights} disabled={disabled || !isAdmin} onChange={(e) => onChange(rule, { ...options, wider_rights: e.target.checked })} />
            <span><b>{t("Also when it may do more")}</b><span className="muted">{isAdmin ? t("Without this, a version that may reach or do more waits for one approval, with the report attached.") : t("Only an administrator can switch this on.")}</span></span></label>
        </div>
      )}
      {note && <div className="banner small">{note}</div>}
    </div>
  );
}
