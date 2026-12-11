import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { useData, useT } from "../lib";
import { Dialog, useJobFlow } from "./ui";

export function RunCatalogTrial({ adapterId, canTrial }: { adapterId: string; canTrial: boolean }) {
  const t = useT();
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [action, setAction] = useState<"trial" | "assessment" | null>(null);
  const [host, setHost] = useState("");
  const flow = useJobFlow();
  const linux = (hosts ?? []).filter((item) => item.platform === "linux" && !item.stale);

  function preview() {
    if (!action) return;
    setAction(null);
    void flow.start(() => api.post<Job>(`/api/catalog/${encodeURIComponent(adapterId)}/${action}`, { host }));
  }

  return <>
    <div className="row wrap">
      <button className="btn" disabled={flow.busy || !!flow.blocked} onClick={() => setAction("assessment")}>{t("Assess images")}</button>
      {canTrial && <button className="btn" disabled={flow.busy || !!flow.blocked} onClick={() => setAction("trial")}>{t("Test compatibility")}</button>}
    </div>
    <Dialog open={action !== null} onClose={() => setAction(null)} title={action === "assessment" ? t("Assess images") : t("Test compatibility")} footer={<>
      <button className="btn" onClick={() => setAction(null)}>{t("Cancel")}</button>
      <button className="btn primary" onClick={preview} disabled={!linux.some((item) => item.id === host)}>{t("Preview")}</button>
    </>}>
      <p>{action === "assessment"
        ? t("List image components and their reported licenses. Known vulnerabilities are checked when the vulnerability data service is configured.")
        : t("OpsTend uses temporary data and credentials. Other applications and the internet are unreachable from the trial.")}</p>
      <label className="lbl">{t("Host")}
        <select className="field" value={host} onChange={(event) => setHost(event.target.value)}>
          <option value="">{t("Choose a reachable Linux host.")}</option>
          {linux.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select>
      </label>
    </Dialog>
    {flow.dialog}
  </>;
}
