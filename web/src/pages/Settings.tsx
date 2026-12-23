// The frame of the settings: which part is open. Each part is its own component, so that a
// part that moves elsewhere takes one line with it.
import type { ReactNode } from "react";
import { Tabs } from "../elements";
import { go, useCan, useIsland, useRoute, useT, type Theme } from "../lib";
import { AiSettings } from "./AiSettings";
import { ApiAccess } from "./ApiAccess";
import { Integrations } from "./Integrations";
import { ModelService } from "./ModelService";
import { Notifications } from "./Notifications";
import { OwnBackup } from "./OwnBackup";
import { PublicEntrySettings } from "./PublicEntry";
import { Recovery } from "./Recovery";
import { SecretsSettings } from "./SecretsSettings";
import { ChangePassword, SignInSecurity } from "./SignInSecurity";
import { StorageSettings } from "./Storage";
import { Users } from "./Users";
import { Appearance } from "./settings/Appearance";
import { Automation } from "./settings/Automation";

export function Settings({ theme, setTheme }: { theme: Theme; setTheme: (t: Theme) => void }) {
  const t = useT();
  const blocked = useIsland();
  const isAdmin = useCan("admin") && blocked === null;
  const route = useRoute();
  const asked = route.params.get("tab") ?? "automation";
  const tab = asked === "offsite" ? "storage" : asked; // the old link
  const parts: [string, string, () => ReactNode][] = [
    ["automation", t("Automation"), () => <Automation />],
    ["ai", t("Zorec & AI"), () => <AiSettings />],
    ...(isAdmin ? [["inference", "Inference", () => <ModelService guided />] as [string, string, () => ReactNode]] : []),
    ["connections", t("Connections"), () => <Integrations />],
    ["api", t("API access"), () => <ApiAccess />],
    ["notifications", t("Notifications"), () => <Notifications />],
    ["secrets", t("Secrets"), () => <SecretsSettings />],
    ["entry", t("Public access"), () => <PublicEntrySettings />],
    ["users", t("Accounts"), () => <Users />],
    ["signin", t("Sign-in security"), () => <><ChangePassword /><SignInSecurity /></>],
    ["recovery", t("OpsTend backup"), () => <><OwnBackup /><Recovery /></>],
    ["storage", t("Storage"), () => <StorageSettings />],
    ["general", t("Appearance and language"), () => <Appearance theme={theme} setTheme={setTheme} />],
  ];
  return (
    <>
      <div className="page-head"><div><h1>{t("Settings")}</h1></div></div>
      <Tabs id="settings/tabs" name={t("Settings")} narrow="choose" items={parts.map(([key, name]) => ({ key, name }))} current={tab} onSelect={(key) => go(`/settings?tab=${key}`)} />
      {parts.find(([key]) => key === tab)?.[2]()}
    </>
  );
}
