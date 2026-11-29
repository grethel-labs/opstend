import { useT } from "../lib";

export type Role = "system" | "app";

/** System services and independent applications: always the same two colours, and
 * always with the word, so that colour is never the only difference. */
export function RolePill({ role }: { role: Role }) {
  const t = useT();
  return <span className={`pill role-${role}`}>{role === "system" ? t("System service") : t("Application")}</span>;
}

export function RoleLegend() {
  const t = useT();
  return (
    <div className="row small legend" role="note">
      <span><i className="swatch role-system" />{t("System service: the system itself needs it")}</span>
      <span><i className="swatch role-app" />{t("Independent application")}</span>
    </div>
  );
}
