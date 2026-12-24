import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Button, Choice, Dialog, Field, type ActionResult } from "../elements";
import { useT } from "../lib";
import { Flow } from "../look/drawings";
import { ReadAgain } from "./ReadAgain";
import { Loading } from "./Loading";

type Target = { host_id: string; name: string; fits: boolean; reasons: string[]; free_cpu: number; free_memory_mb: number; checks?: { outcome: string }[] };
type Plan = { blockers: string[]; targets: Target[]; address: string | null; address_hint: string | null; lan: boolean };

/** Choose where a running application should go; the move itself is a previewed job. */
export function MoveDialog({ workload, name, from, open, onClose, onStart }: {
  workload: string; name: string; from: string; open: boolean; onClose: () => void; onStart: (create: () => Promise<Job>) => Promise<ActionResult>;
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
    return onStart(() => api.post<Job>(`/api/workloads/${workload}/actions`, { action: "move", host, address: address.trim() || null }));
  };
  const to = plan?.targets.find((x) => x.host_id === host)?.name;
  const id = `apps/${workload}/move`;

  return (
    <Dialog id={id} open={open} onClose={onClose} name={t("Move {name}", { name })}
      footer={<><Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={async () => { onClose(); return { ok: true }; }} />
        <Button id={`${id}/preview`} name={t("Create preview")} look="primary" effect="change" disabled={(!host || !plan || plan.blockers.length > 0) && t("Choose a new host first.")} onPress={start} /></>}>
      {!plan ? <Loading /> : (
        <div className="stack" data-testid="move-dialog">
          <p className="small muted">{t("Data is copied while the service runs. It only stops for the last changes, usually a few seconds. If anything fails, it runs on the old host again.")}</p>
          {to && <Flow label={from ? t("{name} moves from {from} to {to}.", { name, from, to }) : t("{name} moves to {to}.", { name, to })}
            stages={[...(from ? [{ things: [{ key: "from", name: from, note: t("now") }] }] : []), { by: from ? name : undefined, things: [{ key: "to", name: to }] }]} />}
          {plan.blockers.map((b) => <div key={b} className="banner warn">{b}</div>)}
          {plan.targets.length === 0 && <p className="muted small">{t("There is no other host yet.")}</p>}
          <Choice id={`${id}/host`} name={t("New host")} look="list" field="move-host" value={host} onChange={setHost}
            options={plan.targets.map((x) => ({
              value: x.host_id, name: x.name, disabled: !x.fits,
              help: x.fits ? t("{cpu} CPU and {memory} MB memory not yet promised to applications", { cpu: x.free_cpu, memory: x.free_memory_mb }) : x.reasons.join(", "),
            }))} />
          <ReadAgain candidates={plan.targets} onRead={() => setRead((n) => n + 1)} />
          {plan.lan && (
            <Field id={`${id}/address`} name={t("Fixed address (optional)")} field="fixed-address" value={address} onChange={setAddress} placeholder={plan.address_hint ?? ""}
              help={t("A free address in your network that moves with the application, so other devices keep reaching it. Without one, its address changes with the host.")} />
          )}
        </div>
      )}
    </Dialog>
  );
}
