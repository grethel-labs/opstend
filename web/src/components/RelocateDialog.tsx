import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Button, Choice, Dialog, Field, type ActionResult } from "../elements";
import { useLang, useT } from "../lib";
import { Flow } from "../look/drawings";
import { Loading } from "./Loading";

type Preview = {
  data_bytes: number | null; downtime_s: number | null; stateless: boolean;
  stays_reachable: string[]; old_copy: { kept_days: number; text: string };
};
type Option = { runtime: string; current: boolean; reason: string; preview: Preview | null };
type OldCopy = { state: string; from_runtime: string; hold_until: string; message: string };
type Plan = { runtime: string; runtimes: Option[]; hold_days: number; old_copy: OldCopy | null };

/** Choose where an application runs (Podman on its host, a container of its own on Proxmox);
 *  the change itself is a previewed job. */
export function RelocateDialog({ workload, name, open, onClose, onStart }: {
  workload: string; name: string; open: boolean; onClose: () => void; onStart: (create: () => Promise<Job>) => Promise<ActionResult>;
}) {
  const t = useT();
  const lang = useLang();
  const [plan, setPlan] = useState<Plan | null>(null);
  const [runtime, setRuntime] = useState("");
  const [days, setDays] = useState("");
  const label = (r: string) => (r === "podman" ? t("Podman on the host") : r === "proxmox-lxc" ? t("A Proxmox container of its own") : r);

  useEffect(() => {
    if (!open) return;
    setPlan(null);
    api.get<Plan>(`/api/workloads/${workload}/relocate`).then((p) => {
      setPlan(p);
      setRuntime(p.runtimes.find((x) => !x.current && !x.reason)?.runtime ?? "");
      setDays(String(p.hold_days));
    }, () => setPlan({ runtime: "", runtimes: [], hold_days: 14, old_copy: null }));
  }, [open, workload]);

  const kept = plan?.old_copy?.state === "held" ? plan.old_copy : null;
  const left = plan?.old_copy?.state === "left" ? plan.old_copy : null;
  const chosen = plan?.runtimes.find((x) => x.runtime === runtime);
  const post = (path: string, body?: object) => () => api.post<Job>(`/api/workloads/${workload}/relocate${path}`, body ?? {});
  const start = (create: () => Promise<Job>) => { onClose(); return onStart(create); };
  const id = `apps/${workload}/relocate`;

  const now = plan ? label(plan.runtime) : "";

  return (
    <Dialog id={id} open={open} onClose={onClose} name={t("Where {name} runs", { name })}
      footer={<><Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={async () => { onClose(); return { ok: true }; }} />
        {!kept && !left && <Button id={`${id}/preview`} name={t("Create preview")} look="primary" effect="change" disabled={(!chosen || !!chosen.reason) && t("Choose another way of running first.")}
          onPress={() => start(post("", { runtime, hold_days: Number(days) }))} />}</>}>
      {!plan ? <Loading /> : (
        <div className="stack" data-testid="relocate-dialog">
          {kept && (
            <div className="banner warn">
              <div className="stack">
                <p>{t("The old copy ({old}) is kept until {until}.", { old: label(kept.from_runtime), until: new Date(kept.hold_until).toLocaleString(lang) })}</p>
                <div className="row">
                  <Button id={`${id}/back`} name={t("Go back to the old copy")} effect="change" onPress={() => start(post("/back"))} />
                  <Button id={`${id}/clean`} name={t("Delete the old copy now")} look="danger" effect="change" onPress={() => start(post("/clean"))} />
                </div>
              </div>
            </div>
          )}
          {left && (
            <div className="banner warn">
              <div className="stack">
                <p>{left.message}</p>
                <div className="row">
                  <Button id={`${id}/clean`} name={t("Remove what is left")} look="danger" effect="change" onPress={() => start(post("/clean"))} />
                </div>
              </div>
            </div>
          )}
          {!kept && !left && (
            <>
              <p className="small muted">{t("Nothing changes before you approve the preview. If a step fails, the application runs in its old place again.")}</p>
              {chosen && !chosen.current && <Flow label={t("{name} moves from {from} to {to}.", { name, from: now, to: label(chosen.runtime) })}
                stages={[{ things: [{ key: "from", name: now, note: t("now") }] }, { by: name, things: [{ key: "to", name: label(chosen.runtime) }] }]} />}
              <Choice id={`${id}/runtime`} name={t("Where it runs")} look="list" field="relocate-runtime" value={runtime} onChange={setRuntime}
                options={plan.runtimes.map((x) => ({ value: x.runtime, name: label(x.runtime), disabled: x.current || !!x.reason, help: x.current ? t("It runs this way now.") : x.reason || undefined }))} />
              {chosen?.preview && (
                <ul className="small">
                  <li>{chosen.preview.stateless ? t("It has no data to copy.") : t("Its data is copied while it runs; it stops only for the last changes.")}</li>
                  {chosen.preview.stays_reachable.map((s) => <li key={s}>{s}</li>)}
                  {/* The server's sentence is about its own number of days, not one typed here. */}
                  <li>{Number(days) === plan.hold_days ? chosen.preview.old_copy.text
                    : Number(days) === 0 ? t("The old copy is deleted as soon as the new place runs. You cannot go back to it.")
                    : t("The old copy stays stopped for the days you enter, and one click brings the application back. Data written meanwhile in the new place comes back with it.")}</li>
                </ul>
              )}
              <Field id={`${id}/hold`} name={t("Keep the old copy for (days)")} field="hold-days" inputMode="numeric" value={days} onChange={(v) => setDays(v.replace(/\D/g, ""))}
                help={t("0 deletes it as soon as the new place runs.")} />
            </>
          )}
        </div>
      )}
    </Dialog>
  );
}
