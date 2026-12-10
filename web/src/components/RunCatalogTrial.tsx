import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { useData, useT } from "../lib";
import { Dialog, useJobFlow } from "./ui";

export function RunCatalogTrial({ adapterId }: { adapterId: string }) {
  const t = useT();
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [open, setOpen] = useState(false);
  const [host, setHost] = useState("");
  const flow = useJobFlow();
  const linux = (hosts ?? []).filter((item) => item.platform === "linux" && !item.stale);

  function preview() {
    setOpen(false);
    void flow.start(() => api.post<Job>(`/api/catalog/${encodeURIComponent(adapterId)}/trial`, { host }));
  }

  return <>
    <button className="btn" disabled={flow.busy || !!flow.blocked} onClick={() => setOpen(true)}>{t("Test compatibility")}</button>
    <Dialog open={open} onClose={() => setOpen(false)} title={t("Test compatibility")} footer={<>
      <button className="btn" onClick={() => setOpen(false)}>{t("Cancel")}</button>
      <button className="btn primary" onClick={preview} disabled={!linux.some((item) => item.id === host)}>{t("Preview")}</button>
    </>}>
      <p>{t("OpsTend uses temporary data and credentials. Other applications and the internet are unreachable from the trial.")}</p>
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
