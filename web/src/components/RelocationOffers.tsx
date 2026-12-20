import { useState } from "react";
import { api, type Job } from "../api";
import { go, useCan, useData, useT } from "../lib";
import { Card } from "./ui";

type Offer = { workload: string; name: string; text: string; stateless: boolean };
type Overview = { offers: Offer[] };

/** OpsTend proposes, never does by itself: move an application on a Proxmox server into
 *  a container of its own. A person can start the preview or decline (remembered). */
export function RelocationOffers() {
  const t = useT();
  const canAct = useCan("operator");
  const { data, reload } = useData<Overview>("/api/relocation");
  const [error, setError] = useState<string | null>(null);
  if (!canAct || !data || data.offers.length === 0) return null;
  const decline = (id: string) => api.post(`/api/workloads/${id}/relocate/decline`, { declined: true }).then(reload, (e) => setError(String((e as Error).message)));
  const preview = (id: string) => api.post<Job>(`/api/workloads/${id}/relocate`, { runtime: "proxmox-lxc" }).then((job) => go(`/jobs/${job.id}`), (e) => setError(String((e as Error).message)));
  return (
    <Card title={t("Proposed: give applications a container of their own")} sub={t("Nothing moves before you approve the preview.")}>
      <ul className="list" data-testid="relocation-offers">
        {data.offers.map((o) => (
          <li key={o.workload} className="item">
            <div><b>{o.name}</b><div className="small muted">{o.text}</div></div>
            <div className="row">
              <button className="btn" onClick={() => void preview(o.workload)}>{t("Create preview")}</button>
              <button className="btn ghost" onClick={() => void decline(o.workload)}>{t("Not now")}</button>
            </div>
          </li>
        ))}
      </ul>
      {error && <div className="banner warn">{error}</div>}
    </Card>
  );
}
