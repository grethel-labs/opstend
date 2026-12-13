import { useState } from "react";
import { api, type Job } from "../api";
import { Card, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { useCan, useData, useLang, useT, when } from "../lib";

type Status = {
  latest_backup: string | null;
  latest_offsite_copy: string | null;
  latest_offsite_verified: string | null;
  latest_offsite_verify_failed: string | null;
  latest_restore_test: string | null;
  latest_restore_test_ok: boolean | null;
  latest_restore_from_offsite: string | null;
  latest_drill: Drill | null;
  problems: string[];
};
export type Drill = {
  scope: string; what: string; ok: boolean; from: "offsite" | "local"; snapshot: string;
  at: string; failure_at: string; recovery_point: string; rpo_s: number; rto_s: number; note: string; by: string; recorded_at?: string;
};
type Row = {
  slot: string;
  title: string;
  provider: string;
  inventory: { kind: "stateful" | "stateless" | "operator" | "planned" } | null;
  status: Status | null;
  providers: { application: string; name: string; status: Status }[];
  problems: string[];
};

/** A length of time as people say it: the two largest units, in the reader's language. */
export function span(seconds: number, lang: string) {
  const unit = (value: number, name: string) => new Intl.NumberFormat(lang, { style: "unit", unit: name, unitDisplay: "narrow" }).format(value);
  const days = Math.floor(seconds / 86400), hours = Math.floor((seconds % 86400) / 3600), minutes = Math.floor((seconds % 3600) / 60);
  if (days) return `${unit(days, "day")} ${unit(hours, "hour")}`;
  if (hours) return `${unit(hours, "hour")} ${unit(minutes, "minute")}`;
  if (minutes) return unit(minutes, "minute");
  return unit(seconds, "second");
}

/** What can be recovered, per service: what is saved, what outside, what was checked and rehearsed. */
export function Recovery() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const inventory = useData<Row[]>(isAdmin ? "/api/disaster/inventory" : null, ["job", "tick"]);
  const drills = useData<Drill[]>(isAdmin ? "/api/disaster/drills" : null, ["tick"]);
  const flow = useJobFlow();
  if (!isAdmin) return null;
  if (!inventory.data || !drills.data) return <Loading />;
  const kinds: Record<string, string> = { stateful: t("keeps data"), stateless: t("keeps no data"), operator: t("managed by you"), planned: t("planned") };
  const line = (label: string, value: string | null, never: string) => (
    <div className="row between small"><span className="muted">{label}</span><span>{value ? when(value, lang) : <span className="muted">{never}</span>}</span></div>
  );
  const steps = (s: Status, workload?: string) => (
    <div className="stack">
      {line(t("Newest backup"), s.latest_backup, t("none yet"))}
      {line(t("Newest copy outside the fleet"), s.latest_offsite_copy, t("none yet"))}
      {line(t("Checked outside (read back and compared)"), s.latest_offsite_verified, t("never"))}
      {s.latest_offsite_verify_failed && <div className="banner warn small">{t("The last check of the copy outside did not pass ({when}).", { when: when(s.latest_offsite_verify_failed, lang) })}</div>}
      {line(t("Newest restore test or drill"), s.latest_restore_test, t("never"))}
      {line(t("Restored from a copy outside"), s.latest_restore_from_offsite, t("never"))}
      {s.latest_drill && <div className="small muted">{t("Last drill: recovery point {rpo}, recovery time {rto}.", { rpo: span(s.latest_drill.rpo_s, lang), rto: span(s.latest_drill.rto_s, lang) })}</div>}
      {workload && s.latest_offsite_copy && (
        <div><button className="btn small" onClick={() => flow.start(() => api.post<Job>("/api/offsite/verify", { workload }))}>{t("Check the copy now")}</button></div>
      )}
    </div>
  );
  return (
    <>
      <Card title={t("Recovery status")} sub={t("For every service: what is saved, whether a copy is outside the fleet, whether that copy was read back and compared, and when recovery was last rehearsed.")} flush>
        {inventory.data.length === 0 && <Empty>{t("Nothing to show yet.")}</Empty>}
        {inventory.data.map((r) => (
          <div key={r.slot} className="item small">
            <div className="row between">
              <span><b>{r.title}</b> <span className="muted">· {r.provider}{r.inventory ? ` · ${kinds[r.inventory.kind] ?? r.inventory.kind}` : ""}</span></span>
              {r.problems.length ? <Pill state="warning">{t("Needs attention")}</Pill> : r.inventory?.kind === "stateful" ? <Pill state="ok">{t("Covered")}</Pill> : <Pill state="unknown">{kinds[r.inventory?.kind ?? "planned"]}</Pill>}
            </div>
            {r.status && steps(r.status)}
            {r.providers.map((p) => (
              <div key={p.application} className="stack"><b>{p.name}</b>{steps(p.status, p.application)}</div>
            ))}
            {r.problems.length > 0 && <ul>{r.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
          </div>
        ))}
      </Card>
      <Drills rows={inventory.data} drills={drills.data} onSaved={drills.reload} />
      {flow.dialog}
    </>
  );
}

const local = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

/** Recorded recovery drills, and the form to record one. */
function Drills({ rows, drills, onSaved }: { rows: Row[]; drills: Drill[]; onSaved: () => void }) {
  const t = useT();
  const lang = useLang();
  const apps = rows.flatMap((r) => r.providers.map((p) => ({ id: p.application, name: p.name })));
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState("fleet");
  const [what, setWhat] = useState("");
  const [ok, setOk] = useState(true);
  const [offsite, setOffsite] = useState(true);
  const [failure, setFailure] = useState(() => local(new Date(Date.now() - 3600000)));
  const [point, setPoint] = useState(() => local(new Date(Date.now() - 7200000)));
  const [done, setDone] = useState(() => local(new Date()));
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/disaster/drills", {
        scope, what, ok, from_offsite: offsite, note,
        failure_at: new Date(failure).toISOString(), recovery_point: new Date(point).toISOString(), recovered_at: new Date(done).toISOString(),
      });
      setOpen(false);
      setWhat("");
      setNote("");
      onSaved();
    } catch (err) {
      setError(String((err as Error).message));
    }
    setBusy(false);
  };
  return (
    <Card title={t("Recovery drills")} sub={t("Rehearse recovery on spare machines, then record what you restored and how long it took. The recovery point is how much was lost; the recovery time is how long it took.")}
      action={<button className="btn small" onClick={() => setOpen(!open)}>{t("Record a drill")}</button>} flush={!open}>
      {open && (
        <form className="stack" onSubmit={save}>
          {error && <div className="banner warn small">{error}</div>}
          <label className="lbl">{t("What was recovered")}
            <select className="field" name="drill-scope" value={scope} onChange={(e) => setScope(e.target.value)}>
              <option value="fleet">{t("The whole fleet")}</option>
              <option value="controller">{t("OpsTend's own state")}</option>
              {apps.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select></label>
          <label className="lbl">{t("What was restored, and onto what")}<input className="field" name="drill-what" maxLength={200} value={what} onChange={(e) => setWhat(e.target.value)} /></label>
          <label className="row small"><input type="checkbox" name="drill-offsite" checked={offsite} onChange={(e) => setOffsite(e.target.checked)} />{t("From the storage outside the fleet (not from a local copy)")}</label>
          <label className="row small"><input type="checkbox" name="drill-ok" checked={ok} onChange={(e) => setOk(e.target.checked)} />{t("It worked: the service served its users again")}</label>
          <div className="row">
            <label className="lbl">{t("The data was taken as lost")}<input className="field" type="datetime-local" name="drill-failure" value={failure} onChange={(e) => setFailure(e.target.value)} /></label>
            <label className="lbl">{t("The copy used is from")}<input className="field" type="datetime-local" name="drill-point" value={point} onChange={(e) => setPoint(e.target.value)} /></label>
            <label className="lbl">{t("It worked again at")}<input className="field" type="datetime-local" name="drill-done" value={done} onChange={(e) => setDone(e.target.value)} /></label>
          </div>
          <label className="lbl">{t("Note (optional)")}<input className="field" name="drill-note" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} /></label>
          <div className="row"><button className="btn primary" disabled={busy || !what}>{t("Save")}</button><button type="button" className="btn ghost" onClick={() => setOpen(false)}>{t("Cancel")}</button></div>
        </form>
      )}
      {!open && drills.length === 0 && <Empty>{t("No drill recorded yet.")}</Empty>}
      {!open && drills.map((d) => (
        <div key={d.recorded_at ?? d.at} className="item small">
          <div className="row between">
            <span><b>{d.what}</b> <span className="muted">· {d.scope} · {when(d.at, lang)}</span></span>
            {d.ok ? <Pill state="ok">{t("Worked")}</Pill> : <Pill state="failed">{t("Failed")}</Pill>}
          </div>
          <span className="muted">{d.from === "offsite" ? t("From the storage outside the fleet") : t("From a local copy")} · {t("Recovery point {rpo}", { rpo: span(d.rpo_s, lang) })} · {t("Recovery time {rto}", { rto: span(d.rto_s, lang) })}</span>
          {d.note && <span>{d.note}</span>}
        </div>
      ))}
    </Card>
  );
}
