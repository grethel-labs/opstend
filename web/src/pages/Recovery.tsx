// What can be recovered, per service: what is saved, what is outside, what was checked and
// rehearsed; and the drills, as a line.
import { useState, type FormEvent } from "react";
import { api, type Job } from "../api";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Fact, Facts, Field, List, Section, State, Switch, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, when } from "../lib";
import { Timeline } from "../look/drawings";
import { Note } from "./storage/common";
import "./storage/storage.css";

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

export function Recovery() {
  const t = useT();
  const isAdmin = useCan("admin");
  const inventory = useData<Row[]>(isAdmin ? "/api/disaster/inventory" : null, ["job", "tick"]);
  const drills = useData<Drill[]>(isAdmin ? "/api/disaster/drills" : null, ["tick"]);
  const flow = useJobFlow();
  if (!isAdmin) return null;
  const failed = inventory.error || drills.error;
  if (failed && !(inventory.data && drills.data)) return <Note id="recovery/load-error" alert>{failed}</Note>;
  if (!inventory.data || !drills.data) return <Loading />;
  const kinds: Record<string, string> = { stateful: t("keeps data"), stateless: t("keeps no data"), operator: t("managed by you"), planned: t("planned") };
  const verify = (workload: string) => flow.start(() => api.post<Job>("/api/offsite/verify", { workload }));
  return (
    <>
      <Section id="recovery" name={t("Recovery status")} sub={t("For every service: what is saved, whether a copy is outside the fleet, whether that copy was read back and compared, and when recovery was last rehearsed.")}>
        <List id="recovery/services" name={t("Services")} items={inventory.data} idOf={(r) => r.slot} nameOf={(r) => r.title} empty={t("Nothing to show yet.")}>
          {(r) => {
            const id = `recovery/services/${r.slot}`;
            const kind = r.inventory ? kinds[r.inventory.kind] ?? r.inventory.kind : "";
            const state = r.problems.length ? { tone: "warn" as const, word: t("Needs attention") }
              : r.inventory?.kind === "stateful" ? { tone: "ok" as const, word: t("Covered") }
              : { tone: "plain" as const, word: kinds[r.inventory?.kind ?? "planned"] };
            // What the state at the right says is not said again beside the name.
            const about = [r.provider, kind].filter((x) => x && x !== state.word && x !== r.inventory?.kind);
            return (
              <div className="stack small wide-line">
                <div className="row between">
                  <span><b>{r.title}</b> {about.length > 0 && <span className="muted">· {about.join(" · ")}</span>}</span>
                  <State tone={state.tone}>{state.word}</State>
                </div>
                {r.status && <Steps id={id} status={r.status} />}
                {r.providers.map((p) => (
                  <div key={p.application} className="stack"><b>{p.name}</b><Steps id={`${id}/${p.application}`} status={p.status} onCheck={() => verify(p.application)} /></div>
                ))}
                {r.problems.length > 0 && <ul>{r.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
              </div>
            );
          }}
        </List>
      </Section>
      <Drills rows={inventory.data} drills={drills.data} onSaved={drills.reload} />
      {flow.dialog}
    </>
  );
}

function Steps({ id, status: s, onCheck }: { id: string; status: Status; onCheck?: () => Promise<ActionResult> }) {
  const t = useT();
  const lang = useLang();
  const line = (key: string, name: string, value: string | null, never: string) => (
    <Fact id={`${id}/${key}`} name={name} value={value ? when(value, lang) : never}>{value ? when(value, lang) : <span className="muted">{never}</span>}</Fact>
  );
  return (
    <div className="stack">
      <Facts>
        {line("backup", t("Newest backup"), s.latest_backup, t("none yet"))}
        {line("offsite", t("Newest copy outside the fleet"), s.latest_offsite_copy, t("none yet"))}
        {line("checked", t("Checked outside (read back and compared)"), s.latest_offsite_verified, t("never"))}
        {line("tested", t("Newest restore test or drill"), s.latest_restore_test, t("never"))}
        {line("from-outside", t("Restored from a copy outside"), s.latest_restore_from_offsite, t("never"))}
      </Facts>
      {s.latest_offsite_verify_failed && <Note id={`${id}/check-failed`}>{t("The last check of the copy outside did not pass ({when}).", { when: when(s.latest_offsite_verify_failed, lang) })}</Note>}
      {s.latest_drill && <div className="small muted">{t("Last drill: recovery point {rpo}, recovery time {rto}.", { rpo: span(s.latest_drill.rpo_s, lang), rto: span(s.latest_drill.rto_s, lang) })}</div>}
      {onCheck && s.latest_offsite_copy && <div><Button id={`${id}/check-copy`} name={t("Check the copy now")} small effect="change" onPress={onCheck} /></div>}
    </div>
  );
}

const local = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

/** Recorded recovery drills, and the form to record one. */
function Drills({ rows, drills, onSaved }: { rows: Row[]; drills: Drill[]; onSaved: () => void }) {
  const t = useT();
  const lang = useLang();
  const apps = rows.flatMap((r) => r.providers.map((p) => ({ id: p.application, name: p.name })));
  const [open, setOpen] = useState(false);
  const scopes = [{ value: "fleet", name: t("The whole fleet") }, { value: "controller", name: t("OpsTend's own state") }, ...apps.map((a) => ({ value: a.id, name: a.name }))];
  const scopeName = (scope: string) => scopes.find((s) => s.value === scope)?.name ?? scope;
  const key = (d: Drill) => d.recorded_at ?? d.at;
  const worked = drills.filter((d) => d.ok).length;
  return (
    <Section id="recovery/drills" name={t("Recovery drills")} sub={t("Rehearse recovery on spare machines, then record what you restored and how long it took. The recovery point is how much was lost; the recovery time is how long it took.")}
      action={<Button id="recovery/drills/record" name={t("Record a drill")} small effect="look" pressed={open} onPress={() => setOpen(!open)} />}>
      {open ? <DrillForm scopes={scopes} onDone={(saved) => { setOpen(false); if (saved) onSaved(); }} /> : (
        <div className="stack">
          {drills.length > 0 && (
            <Timeline label={t("Recovery drills, the newest first: {count}, of which {worked} worked.", { count: String(drills.length), worked: String(worked) })}
              events={drills.map((d) => ({ key: key(d), name: d.what, when: when(d.at, lang), by: "person", state: d.ok ? { tone: "ok", word: t("Worked") } : { tone: "bad", word: t("Failed") } }))} />
          )}
          <List id="recovery/drills/list" name={t("Recorded drills")} items={drills} idOf={key} nameOf={(d) => d.what} empty={t("No drill recorded yet.")}>
            {(d) => (
              <div className="stack small wide-line">
                <span><b>{d.what}</b> <span className="muted">· {scopeName(d.scope)}</span></span>
                <span className="muted">{d.from === "offsite" ? t("From the storage outside the fleet") : t("From a local copy")} · {t("Recovery point {rpo}", { rpo: span(d.rpo_s, lang) })} · {t("Recovery time {rto}", { rto: span(d.rto_s, lang) })}</span>
                {d.note && <span>{d.note}</span>}
              </div>
            )}
          </List>
        </div>
      )}
    </Section>
  );
}

function DrillForm({ scopes, onDone }: { scopes: { value: string; name: string }[]; onDone: (saved: boolean) => void }) {
  const t = useT();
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
  async function save(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/disaster/drills", {
        scope, what, ok, from_offsite: offsite, note,
        failure_at: new Date(failure).toISOString(), recovery_point: new Date(point).toISOString(), recovered_at: new Date(done).toISOString(),
      });
      onDone(true);
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  const off = !what && t("Say what was restored first.");
  return (
    <form className="stack" onSubmit={(e: FormEvent) => { e.preventDefault(); if (!off && !busy) void save(); }}>
      {error && <Note id="recovery/drills/form/error" alert>{error}</Note>}
      <Choice id="recovery/drills/form/scope" name={t("What was recovered")} field="drill-scope" value={scope} onChange={setScope} options={scopes} />
      <Field id="recovery/drills/form/what" name={t("What was restored, and onto what")} field="drill-what" maxLength={200} value={what} onChange={setWhat} />
      <Switch id="recovery/drills/form/offsite" name={t("From the storage outside the fleet (not from a local copy)")} field="drill-offsite" on={offsite} onChange={setOffsite} />
      <Switch id="recovery/drills/form/ok" name={t("It worked: the service served its users again")} field="drill-ok" on={ok} onChange={setOk} />
      <div className="storage-keep">
        <Field id="recovery/drills/form/failure" name={t("The data was taken as lost")} type="datetime-local" field="drill-failure" value={failure} onChange={setFailure} />
        <Field id="recovery/drills/form/point" name={t("The copy used is from")} type="datetime-local" field="drill-point" value={point} onChange={setPoint} />
        <Field id="recovery/drills/form/done" name={t("It worked again at")} type="datetime-local" field="drill-done" value={done} onChange={setDone} />
      </div>
      <Field id="recovery/drills/form/note" name={t("Note (optional)")} field="drill-note" maxLength={500} value={note} onChange={setNote} />
      <div className="row">
        <Button id="recovery/drills/form/save" name={t("Save")} look="primary" effect="change" call="POST /api/disaster/drills" submit busy={busy} disabled={off} onPress={save} />
        <Button id="recovery/drills/form/cancel" name={t("Cancel")} look="quiet" effect="look" onPress={() => onDone(false)} />
      </div>
    </form>
  );
}
