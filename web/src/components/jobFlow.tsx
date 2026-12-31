// A change as a job: make it, show what it does, approve it where the person is.
import { useProof } from "./ApprovalProof";
import { useEffect, useRef, useState } from "react";
import { api, onWaitingChange, StillWaiting, type Job } from "../api";
import { Button, Dialog as Sheet, Link, type ActionResult } from "../elements";
import { go, useData, useIsland, useT, watchLeaving, inMyTime, useLang } from "../lib";

/** What each step of a waiting job of settings changes, in full. The job itself, which everybody
 * reads, shows only the beginning of an address or a topic; who may read it on its page gets the
 * whole value here before deciding. Empty for everybody else and for every other job. */
export function useWholeValues(job: Job | null): string[] {
  const waits = job !== null && ["awaiting_approval", "scheduled"].includes(job.state)
    && job.steps.some((s) => Object.keys((s.params?.private ?? {}) as object).length > 0);
  const { data } = useData<{ effects: string[] }>(waits ? `/api/settings/changes/${job.id}` : null);
  return waits && data ? data.effects : [];
}

/** Create a job preview, show its effect, then approve it in the same dialog. `after` names the
 * page to open once a job is approved. `holder`: the job that holds what the page changes
 * just now; a refusal leads to it. `start` answers with the job in preview, as an action
 * with the effect "change" has to. */
export function useJobFlow(after: (job: Job) => string = (job) => `/jobs/${job.id}`, holder?: string) {
  const t = useT();
  const lang = useLang();
  // Cut off from the cluster, no job can be made or approved: say so instead of trying.
  const blocked = useIsland();
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start(create: () => Promise<Job>): Promise<ActionResult> {
    if (blocked) {
      setError(blocked);
      return { ok: false, reason: blocked };
    }
    setError(null);
    setBusy(true);
    try {
      const made = await create();
      setJob(made);
      return { ok: true, job: made.id };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  async function approve(): Promise<ActionResult> {
    if (!job) return { ok: false, reason: t("That did not work") };
    setBusy(true);
    // Where the person is now: approving can take a while (a short job runs before the
    // answer comes), and whoever went elsewhere meanwhile is not taken away from there.
    const left = watchLeaving();
    try {
      await api.post(`/api/jobs/${job.id}/approve`, { fingerprint: job.fingerprint, ...proof.body });
      proof.forget();
      const next = after(job);
      setJob(null);
      if (!left()) go(next);
      return { ok: true, job: job.id };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  const whole = useWholeValues(job);
  const proof = useProof("job-preview/proof", job);
  const close = () => { setJob(null); setError(null); };
  const dialog = (
    <Sheet
      id="job-preview"
      open={job !== null || error !== null}
      onClose={close}
      name={job ? job.title : t("That did not work")}
      // Closed, it has no buttons: a page may hold several of these, and none of them is there.
      footer={(job !== null || error !== null) && (
        <>
          <Button id="job-preview/cancel" name={t("Cancel")} effect="look" onPress={close} />
          {job && <Link id="job-preview/later" name={t("Decide later")} look="plain" to={`/jobs/${job.id}`} onOpen={() => setJob(null)} />}
          {job && <Button id="job-preview/approve" name={t("Approve and run")} look="primary" effect="change" by="person" call="POST /api/jobs/{}/approve" busy={busy} onPress={approve} />}
        </>
      )}
    >
      {error && <div className="banner warn">{error}</div>}
      {error && holder && holder !== job?.id && <div className="row"><Link id="job-preview/holder" name={t("To the job")} to={`/jobs/${holder}`} onOpen={close} /></div>}
      {job && (
        <>
          <p className="muted small">{t("This happens when you approve. OpsTend checks the result afterwards.")}</p>
          <ol className="steps">
            {job.steps.map((s, i) => (
              <li key={i}><span className="dot">{i + 1}</span><div style={{ whiteSpace: "pre-line" }}>{whole[i] ?? (s.title || s.effect)}</div></li>
            ))}
          </ol>
          {proof.fields}
          {job.reason && <p className="small muted">{t("Reason")}: {inMyTime(job.reason, lang)}</p>}
        </>
      )}
    </Sheet>
  );
  return { start, dialog, busy, blocked, open: job !== null || error !== null };
}

/** The preview for every call that answers with a job instead of a change (`api.ts`), in one
 * place: no page says "Saved" while its change only waits. */
export function WaitingChange() {
  const t = useT();
  const asked = useRef<{ id: string; approved?: boolean; done: () => void; fail: (why: Error) => void } | null>(null);
  const { start, dialog, open } = useJobFlow(() => {
    if (asked.current) asked.current.approved = true;
    return window.location.hash.slice(1); // stay on the page
  });
  const waits = () => new StillWaiting(t("Not changed yet: the job waits under Jobs."));
  const [slow, setSlow] = useState<string | null>(null); // a job that runs longer than a page waits
  useEffect(() => onWaitingChange((job) => new Promise<void>((done, fail) => {
    asked.current?.fail(waits());
    asked.current = { id: job.id, done, fail };
    void start(async () => job);
  })));
  useEffect(() => {
    const now = asked.current;
    if (open || !now) return;
    asked.current = null;
    if (now.approved) finished(now.id).then((job) => {
      if (job?.state === "succeeded") return now.done();
      if (!job) setSlow(now.id);
      now.fail(job ? new Error([job.message, reasonOf(job)].filter(Boolean).join(" ")) : new StillWaiting(t("Approved, still running: see Jobs.")));
    }, now.fail);
    else now.fail(waits());
  }, [open]);
  return (
    <>
      {dialog}
      <Sheet id="job-slow" open={slow !== null} onClose={() => setSlow(null)} name={t("Approved, still running: see Jobs.")}
        footer={slow !== null && <Link id="job-slow/job" name={t("To the job")} look="primary" to={`/jobs/${slow}`} onOpen={() => setSlow(null)} />}>
        <p>{t("The page shows what holds now. The change follows when the job has run.")}</p>
      </Sheet>
    </>
  );
}

const PATIENCE = 60_000; // ms a page waits for its job: it may wait for another one, or for a leader

/** What the step that failed said. */
const reasonOf = (job: Job) => job.steps.find((s) => s.state === "failed")?.error ?? "";

/** The job once it has ended, or null if that takes too long. */
async function finished(id: string): Promise<Job | null> {
  for (const end = Date.now() + PATIENCE; Date.now() < end;) {
    const { job } = await api.get<{ job: Job }>(`/api/jobs/${id}`);
    if (!["scheduled", "running", "verifying"].includes(job.state)) return job;
    await new Promise((next) => window.setTimeout(next, 400));
  }
  return null;
}

/** `wrap`: the tabs go onto a second line on a narrow screen instead of scrolling out of sight. */
