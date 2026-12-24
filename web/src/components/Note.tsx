import { Text } from "../elements";
import { useT } from "../lib";

/** A sentence in a coloured box, that Zorec can point at too. `tone: "plain"`: without a box. */
export function Note({ id, name, tone = "warn", alert = false, quiet = false, children }: { id: string; name?: string; tone?: "warn" | "ok" | "info" | "plain"; alert?: boolean; quiet?: boolean; children: string }) {
  const t = useT();
  return (
    <Text id={id} name={name ?? t("Notice")} value={children} quiet={quiet}>
      {tone === "plain" ? <span className="small">{children}</span> : <div className={`banner ${tone} small`} role={alert ? "alert" : undefined}>{children}</div>}
    </Text>
  );
}
