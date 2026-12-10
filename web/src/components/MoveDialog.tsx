import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { useT } from "../lib";
import { ReadAgain } from "./ReadAgain";
import { Dialog, Loading } from "./ui";

type Target = { host_id: string; name: string; fits: boolean; reasons: string[]; free_cpu: number; free_memory_mb: number; checks?: { outcome: string }[] };
type Plan = { blockers: string[]; targets: Target[]; address: string | null; address_hint: string | null; lan: boolean };

/** Choose where a running application should go; the move itself is a previewed job. */
export function MoveDialog({ workload, name, open, onClose, onStart }: {
  workload: string; name: string; open: boolean; onClose: () => void; onStart: (create: () => Promise<Job>) => void;
}) {
  const t = useT();
  const [plan, setPlan] = useState<Plan | null>(null);
  const [host, setHost] = useState("");
  const [address, setAddress] = useState("");
  const [read, setRead] = useState(0);

  useEffect(() => {
    if (!open) return;
    setPlan(null);
    api.get<Plan>(`/api/workloads/${workload}/move-targets`).then((p) => {
      setPlan(p);
      setAddress(p.address ?? "");
      setHost(p.targets.find((x) => x.fits)?.host_id ?? "");
    }, () => setPlan({ blockers: [t("That did not work")], targets: [], address: null, address_hint: null, lan: false }));
  }, [open, workload, t, read]);

  const start = () => {
    onClose();
    onStart(() => api.post<Job>(`/api/workloads/${workload}/actions`, { action: "move", host, address: address.trim() || null }));
  };

  return (
    <Dialog open={open} onClose={onClose} title={t("Move {name}", { name })}
      footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn primary" disabled={!host || !plan || plan.blockers.length > 0} onClick={start}>{t("Create preview")}</button></>}>
      {!plan ? <Loading /> : (
        <div className="stack" data-testid="move-dialog">
          <p className="small muted">{t("Data is copied while the service runs. It only stops for the last changes, usually a few seconds. If anything fails, it runs on the old host again.")}</p>
          {plan.blockers.map((b) => <div key={b} className="banner warn">{b}</div>)}
          <fieldset className="choices">
            <legend className="small"><b>{t("New host")}</b></legend>
            {plan.targets.length === 0 && <p className="muted small">{t("There is no other host yet.")}</p>}
            {plan.targets.map((x) => (
              <label key={x.host_id} className={`choice${x.fits ? "" : " off"}`}>
                <input type="radio" name="move-host" value={x.host_id} checked={host === x.host_id} disabled={!x.fits} onChange={() => setHost(x.host_id)} />
                <span>
                  <b>{x.name}</b>
                  <span className="small muted">{x.fits
                    ? t("{cpu} CPU and {memory} MB memory free", { cpu: x.free_cpu, memory: x.free_memory_mb })
                    : x.reasons.join(", ")}</span>
                </span>
              </label>
            ))}
            <ReadAgain candidates={plan.targets} onRead={() => setRead((n) => n + 1)} />
          </fieldset>
          {plan.lan && (
            <label className="lbl">
              {t("Fixed address (optional)")}
              <input className="field" name="fixed-address" value={address} onChange={(e) => setAddress(e.target.value)} placeholder={plan.address_hint ?? ""} />
              <span className="small muted">{t("A free address in your network that moves with the application, so other devices keep reaching it. Without one, its address changes with the host.")}</span>
            </label>
          )}
        </div>
      )}
    </Dialog>
  );
}
