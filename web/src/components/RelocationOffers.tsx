import { useState } from "react";
import { api, type Job } from "../api";
import { Button, List, Section, Waits } from "../elements";
import { go, useCan, useData, useT } from "../lib";

type Offer = { workload: string; name: string; text: string; stateless: boolean; to: string };
type Overview = { offers: Offer[] };

/** OpsTend proposes, never does by itself: move an application on a Proxmox server into
 *  a container of its own. A person can start the preview or decline (remembered). */
export function RelocationOffers() {
  const t = useT();
  const canAct = useCan("operator");
  const { data, reload, waiting } = useData<Overview>("/api/relocation");
  const [error, setError] = useState<string | null>(null);
  if (!canAct || !data || data.offers.length === 0) return <Waits on={waiting} />;
  const fail = (e: unknown) => { setError(String((e as Error).message)); return { ok: false, reason: String((e as Error).message) } as const; };
  const decline = async (id: string) => {
    try { await api.post(`/api/workloads/${id}/relocate/decline`, { declined: true }); reload(); return { ok: true } as const; } catch (e) { return fail(e); }
  };
  const preview = async ({ workload: id, to }: Offer) => {
    try { const job = await api.post<Job>(`/api/workloads/${id}/relocate`, { runtime: to }); go(`/jobs/${job.id}`); return { ok: true, job: job.id } as const; } catch (e) { return fail(e); }
  };
  return (
    <Section id="relocation" name={t("Proposed: give applications a container of their own")} sub={t("Nothing moves before you approve the preview.")} data-waits="" flush>
      <div data-testid="relocation-offers" data-shop="offers">
        <List id="relocation/offers" name={t("Proposed: give applications a container of their own")} items={data.offers} idOf={(o) => o.workload} nameOf={(o) => o.name}>
          {(o) => (
            <div className="waiting-row">
              <span><b>{o.name}</b> <span className="small muted">{o.text}</span></span>
              <span className="row">
                <Button id={`relocation/offers/${o.workload}/preview`} name={t("Create preview")} small effect="change" onPress={() => preview(o)} />
                <Button id={`relocation/offers/${o.workload}/decline`} name={t("Not now")} small look="quiet" effect="change" by="person" onPress={() => decline(o.workload)} />
              </span>
            </div>
          )}
        </List>
      </div>
      {error && <div className="banner warn small">{error}</div>}
    </Section>
  );
}
