import { Text } from "../elements";
import { useT } from "../lib";

/** A sentence in a coloured box, that Zorec can point at too. */
export function Note({ id, tone = "warn", alert = false, children }: { id: string; tone?: "warn" | "ok" | "info"; alert?: boolean; children: string }) {
  const t = useT();
  return (
    <Text id={id} name={t("Notice")} value={children}>
      <div className={`banner ${tone} small`} role={alert ? "alert" : undefined}>{children}</div>
    </Text>
  );
}
