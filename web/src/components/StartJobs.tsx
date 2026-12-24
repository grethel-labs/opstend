import { useEffect, useState } from "react";
import { api } from "../api";
import { useLang, useT, useTn, when } from "../lib";
import { type ActionResult, Button, Choice, Dialog, Field, List, Text } from "../elements";
import { Loading } from "./Loading";
import "../pages/jobs.css";

type Row = {
  id: string; title: string; target: string; state: string; not_before: string | null; fingerprint: string;
  effects: string[]; can_start: boolean; why_not: string | null;
};
type Waiting = { jobs: Row[]; next_window: string; timezone: string };
type Result = { started: string[]; skipped: { id: string; reason: string }[] };
type Choice_ = "now" | "window" | "at";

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
  const [choice, setChoice] = useState<Choice_>("now");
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

  async function run(): Promise<ActionResult> {
    setBusy(true); setError(null);
    try {
      if (only) {
        await api.post(`/api/jobs/${only}/start`, { ...body, fingerprint: startable[0]?.fingerprint });
        setResult({ started: [only], skipped: [] });
      } else {
        setResult(await api.post<Result>("/api/jobs/start", { ...body, jobs: startable.map((j) => ({ id: j.id, fingerprint: j.fingerprint })) }));
      }
      onDone();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  const title = only ? t("Run this job") : t("Run all waiting jobs");
  const close = () => { onClose(); return { ok: true } as const; };
  return (
    <Dialog id="start-jobs" name={title} open={open} onClose={onClose}
      footer={result ? <Button id="start-jobs/close" name={t("Close")} look="primary" effect="look" onPress={close} /> : (
        <>
          <Button id="start-jobs/cancel" name={t("Cancel")} effect="look" onPress={close} />
          <Button id="start-jobs/run" name={t("Run")} look="primary" effect="change" by="person" call={only ? "POST /api/jobs/{}/start" : "POST /api/jobs/start"} busy={busy}
            disabled={!data ? t("Loading …") : startable.length === 0 ? t("Nothing is waiting.") : choice === "at" && !at && t("Choose a time first.")} onPress={run} />
        </>
      )}>
      {error && <div className="banner warn">{error}</div>}
      {!open ? null : !data && !error ? <Loading /> : data && result ? (
        <div className="stack" data-testid="start-result">
          <Text id="start-jobs/result" name={title}>{tn("{count} job started.", "{count} jobs started.", result.started.length, { count: result.started.length })}</Text>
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
              <List id="start-jobs/list" name={t("Jobs")} items={rows} idOf={(j) => j.id} nameOf={(j) => j.title} data-testid="start-list">
                {(j) => (
                  <div className={j.can_start ? "start-row" : "start-row muted"}>
                    <div><b>{j.title}</b><span className="small muted"> · {j.target}</span></div>
                    {j.effects.map((e, i) => <div key={i} className="small muted">{e}</div>)}
                    {!j.can_start && <div className="small">{j.why_not}</div>}
                  </div>
                )}
              </List>
              <Choice id="start-jobs/when" name={t("When should it start?")} look="list" field="start-when" value={choice} onChange={(v) => setChoice(v as Choice_)}
                options={[
                  { value: "now", name: t("Now") },
                  { value: "window", name: t("In the next maintenance window ({time})", { time: when(data.next_window, lang) }) },
                  { value: "at", name: t("At a set time") },
                ]} />
              <Field id="start-jobs/at" name={t("At a set time")} labelHidden type="datetime-local" field="start-at" value={at}
                help={t("Time zone {zone}", { zone: data.timezone })} onChange={(v) => { setAt(v); setChoice("at"); }} />
            </>
          )}
        </div>
      )}
    </Dialog>
  );
}
