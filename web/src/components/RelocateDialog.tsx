import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { useT } from "../lib";
import { Dialog, Loading } from "./ui";

type Preview = {
  data_bytes: number | null; downtime_s: number | null; stateless: boolean;
  stays_reachable: string[]; old_copy: { kept_days: number; text: string };
};
type Option = { runtime: string; current: boolean; reason: string; preview: Preview | null };
type OldCopy = { state: string; from_runtime: string; hold_until: string };
type Plan = { runtime: string; runtimes: Option[]; hold_days: number; old_copy: OldCopy | null };

/** Choose where an application runs (Podman on its host, a container of its own on Proxmox);
 *  the change itself is a previewed job. */
export function RelocateDialog({ workload, name, open, onClose, onStart }: {
  workload: string; name: string; open: boolean; onClose: () => void; onStart: (create: () => Promise<Job>) => void;
}) {
  const t = useT();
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
  const chosen = plan?.runtimes.find((x) => x.runtime === runtime);
  const post = (path: string, body?: object) => () => api.post<Job>(`/api/workloads/${workload}/relocate${path}`, body ?? {});
  const start = (create: () => Promise<Job>) => { onClose(); onStart(create); };

  return (
    <Dialog open={open} onClose={onClose} title={t("Where {name} runs", { name })}
      footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
        {!kept && <button className="btn primary" disabled={!chosen || !!chosen.reason}
          onClick={() => start(post("", { runtime, hold_days: Number(days) }))}>{t("Create preview")}</button>}</>}>
      {!plan ? <Loading /> : (
        <div className="stack" data-testid="relocate-dialog">
          {kept && (
            <div className="banner warn">
              <p>{t("The old copy ({old}) is kept until {until}.", { old: label(kept.from_runtime), until: new Date(kept.hold_until).toLocaleString() })}</p>
              <div className="row">
                <button className="btn" onClick={() => start(post("/back"))}>{t("Go back to the old copy")}</button>
                <button className="btn danger" onClick={() => start(post("/clean"))}>{t("Delete the old copy now")}</button>
              </div>
            </div>
          )}
          {!kept && (
            <>
              <p className="small muted">{t("Nothing changes before you approve the preview. If a step fails, the application runs in its old place again.")}</p>
              <fieldset className="choices">
                <legend className="small"><b>{t("Where it runs")}</b></legend>
                {plan.runtimes.map((x) => (
                  <label key={x.runtime} className={`choice${x.current || x.reason ? " off" : ""}`}>
                    <input type="radio" name="relocate-runtime" value={x.runtime} checked={runtime === x.runtime}
                      disabled={x.current || !!x.reason} onChange={() => setRuntime(x.runtime)} />
                    <span>
                      <b>{label(x.runtime)}</b>
                      <span className="small muted">{x.current ? t("It runs this way now.") : x.reason}</span>
                    </span>
                  </label>
                ))}
              </fieldset>
              {chosen?.preview && (
                <ul className="small">
                  <li>{chosen.preview.stateless ? t("It has no data to copy.") : t("Its data is copied while it runs; it stops only for the last changes.")}</li>
                  {chosen.preview.stays_reachable.map((s) => <li key={s}>{s}</li>)}
                  <li>{chosen.preview.old_copy.text}</li>
                </ul>
              )}
              <label className="lbl">
                {t("Keep the old copy for (days)")}
                <input className="field" name="hold-days" inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value.replace(/\D/g, ""))} />
                <span className="small muted">{t("0 deletes it as soon as the new place runs.")}</span>
              </label>
            </>
          )}
        </div>
      )}
    </Dialog>
  );
}
