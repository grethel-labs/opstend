import { useEffect, useState } from "react";
import { api } from "../api";
import { useLang, useT, useTn, when } from "../lib";
import { Dialog, Loading } from "./ui";

type Row = {
  id: string; title: string; target: string; state: string; not_before: string | null; fingerprint: string;
  effects: string[]; can_start: boolean; why_not: string | null;
};
type Waiting = { jobs: Row[]; next_window: string; timezone: string };
type Result = { started: string[]; skipped: { id: string; reason: string }[] };
type Choice = "now" | "window" | "at";

/** Run waiting jobs now, in the next maintenance window or at a set time: one job (`only`) or
 * every job that awaits approval or the window. The person sees the list first; what they
 * confirm is exactly these jobs with their fingerprints. */
export function StartJobs({ only, open, onClose, onDone }: {
  only?: string; open: boolean; onClose: () => void; onDone: () => void;
}) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const [data, setData] = useState<Waiting | null>(null);
  const [choice, setChoice] = useState<Choice>("now");
  const [at, setAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Result | null>(null);

  useEffect(() => {
    if (!open) return;
    setData(null); setError(null); setResult(null); setChoice("now"); setAt("");
    api.get<Waiting>("/api/jobs/waiting").then(setData, (e: Error) => setError(String(e.message)));
  }, [open]);

  const rows = (data?.jobs ?? []).filter((j) => !only || j.id === only);
  const startable = rows.filter((j) => j.can_start);
  const body = { when: choice, at: choice === "at" ? at : undefined };

  async function run() {
    setBusy(true); setError(null);
    try {
      if (only) {
        await api.post(`/api/jobs/${only}/start`, { ...body, fingerprint: startable[0]?.fingerprint });
        setResult({ started: [only], skipped: [] });
      } else {
        setResult(await api.post<Result>("/api/jobs/start", { ...body, jobs: startable.map((j) => ({ id: j.id, fingerprint: j.fingerprint })) }));
      }
      onDone();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  const title = only ? t("Run this job") : t("Run all waiting jobs");
  return (
    <Dialog open={open} onClose={onClose} title={title}
      footer={result ? <button className="btn primary" onClick={onClose}>{t("Close")}</button> : (
        <>
          <button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn primary" disabled={busy || startable.length === 0 || (choice === "at" && !at)} onClick={run}>{t("Run")}</button>
        </>
      )}>
      {error && <div className="banner warn">{error}</div>}
      {!open ? null : !data && !error ? <Loading /> : data && result ? (
        <div className="stack" data-testid="start-result">
          <p>{tn("{count} job started.", "{count} jobs started.", result.started.length, { count: result.started.length })}</p>
          {result.skipped.length > 0 && (
            <>
              <p className="small"><b>{t("Skipped")}</b></p>
              <ul className="small">{result.skipped.map((s) => {
                const row = data.jobs.find((j) => j.id === s.id);
                return <li key={s.id}>{row ? row.title : s.id}: {s.reason}</li>;
              })}</ul>
            </>
          )}
        </div>
      ) : data && (
        <div className="stack" data-testid="start-dialog">
          {rows.length === 0 ? <p className="muted">{t("Nothing is waiting.")}</p> : (
            <>
              <p className="small muted">{t("These jobs wait for an approval or for the maintenance window. Only the jobs listed here start. A job that changed in the meantime is skipped.")}</p>
              <ul className="list" data-testid="start-list">
                {rows.map((j) => (
                  <li key={j.id} className={j.can_start ? "" : "muted"}>
                    <b>{j.title}</b><span className="sub"> · {j.target}</span>
                    {j.effects.map((e, i) => <div key={i} className="small muted">{e}</div>)}
                    {!j.can_start && <div className="small">{j.why_not}</div>}
                  </li>
                ))}
              </ul>
              <fieldset className="choices">
                <legend className="small"><b>{t("When should it start?")}</b></legend>
                <label className="choice"><input type="radio" name="start-when" checked={choice === "now"} onChange={() => setChoice("now")} /><span><b>{t("Now")}</b></span></label>
                <label className="choice"><input type="radio" name="start-when" checked={choice === "window"} onChange={() => setChoice("window")} />
                  <span><b>{t("In the next maintenance window ({time})", { time: when(data.next_window, lang) })}</b></span></label>
                <label className="choice"><input type="radio" name="start-when" checked={choice === "at"} onChange={() => setChoice("at")} />
                  <span><b>{t("At a set time")}</b>
                    <input className="field" type="datetime-local" name="start-at" aria-label={t("At a set time")} value={at}
                      onFocus={() => setChoice("at")} onChange={(e) => { setAt(e.target.value); setChoice("at"); }} />
                    <span className="small muted">{t("Time zone {zone}", { zone: data.timezone })}</span></span></label>
              </fieldset>
            </>
          )}
        </div>
      )}
    </Dialog>
  );
}
