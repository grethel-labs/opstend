import { useT } from "../lib";
import { capitalise } from "./filter";

/** The name of a catalog category id in the reader's language; an unknown id shows with a capital. */
export function useCategoryName() {
  const t = useT();
  const names: Record<string, string> = {
    ai: t("AI"), communication: t("Communication"), development: t("Development"), iot: t("IoT"), media: t("Media"),
    monitoring: t("Monitoring"), network: t("Network"), office: t("Office"), productivity: t("Productivity"),
    security: t("Security"), tools: t("Tools"), data: t("Data"), storage: t("Storage"), backup: t("Backup"),
  };
  return (id: string) => names[id.toLowerCase()] ?? capitalise(id);
}
