import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { Button, Choice, Dialog, type ActionResult } from "../elements";
import { useData, useT } from "../lib";
import { useJobFlow } from "./jobFlow";

export function RunCatalogTrial({ adapterId, canTrial }: { adapterId: string; canTrial: boolean }) {
  const t = useT();
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [action, setAction] = useState<"trial" | "assessment" | null>(null);
  const [host, setHost] = useState("");
  const flow = useJobFlow();
  const linux = (hosts ?? []).filter((item) => item.platform === "linux" && !item.stale);
  const base = `catalog/${adapterId}`;
  const off = flow.blocked || (flow.busy && t("Reading…")) || false;
  const open = (which: "trial" | "assessment") => async (): Promise<ActionResult> => { setAction(which); return { ok: true }; };

  function preview(): Promise<ActionResult> {
    const chosen = action;
    setAction(null);
    return flow.start(() => api.post<Job>(`/api/catalog/${encodeURIComponent(adapterId)}/${chosen}`, { host }));
  }
  const title = action === "assessment" ? t("Assess images") : t("Test compatibility");

  return <>
    <div className="row wrap">
      <Button id={`${base}/assess`} name={t("Assess images")} effect="look" disabled={off} onPress={open("assessment")} />
      {canTrial && <Button id={`${base}/trial`} name={t("Test compatibility")} effect="look" disabled={off} onPress={open("trial")} />}
    </div>
    <Dialog id={`${base}/run`} name={title} open={action !== null} onClose={() => setAction(null)} footer={<>
      <Button id={`${base}/run/cancel`} name={t("Cancel")} effect="look" onPress={async () => { setAction(null); return { ok: true }; }} />
      <Button id={`${base}/run/preview`} name={t("Preview")} look="primary" effect="change" onPress={preview} disabled={!linux.some((item) => item.id === host) && t("Choose a reachable Linux host.")} />
    </>}>
      <p>{action === "assessment"
        ? t("List image components and their reported licenses. Known vulnerabilities are checked when the vulnerability data service is configured.")
        : t("OpsTend uses temporary data and credentials. Other applications and the internet are unreachable from the trial.")}</p>
      <Choice id={`${base}/run/host`} name={t("Host")} field="trial-host" value={host} onChange={setHost}
        options={[{ value: "", name: t("Choose a reachable Linux host.") }, ...linux.map((item) => ({ value: item.id, name: item.name }))]} />
    </Dialog>
    {flow.dialog}
  </>;
}
