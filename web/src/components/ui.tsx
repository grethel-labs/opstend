import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, onWaitingChange, type Health, type Job } from "../api";
import { BigFact, Button, Dialog as Sheet, Link, Meter as FullMeter, Section, State, Tabs as Sides, type ActionResult, type Tone } from "../elements";
import { go, useData, useIsland, useT, watchLeaving } from "../lib";

// Pages that have not moved to elements/ yet take their parts from here: the same parts in the
// same look, without an id, so they are not in the index of the page. New code and pages that
// move import from elements/ and give an id. This file goes when the last page has moved.

export function Card({ title, ...rest }: { title?: ReactNode; sub?: ReactNode; action?: ReactNode; children: ReactNode; flush?: boolean }) {
  return <Section id={null} title={title} {...rest} />;
}

export function Kpi({ label, value, hint, onClick }: { label: string; value: ReactNode; hint?: ReactNode; onClick?: () => void }) {
  return <BigFact id={null} name={label} hint={hint} onOpen={onClick}>{value}</BigFact>;
}

const TONE: Record<string, Tone> = {
  ok: "ok", running: "ok", succeeded: "ok", healthy: "ok", done: "ok", handling: "info",
  warning: "warn", medium: "warn", waiting: "warn", awaiting_approval: "warn", scheduled: "info", verifying: "info", paused: "warn", suspect: "warn",
  critical: "bad", high: "bad", failed: "bad", rolled_back: "bad", needs_operator: "bad", down: "bad", rejected: "plain",
  low: "info", stopped: "plain", unknown: "plain", maintenance: "info", previewed: "plain", cancelled: "plain",
};

export function Pill({ state, children }: { state: string; children?: ReactNode }) {
  const t = useT();
  const labels: Record<string, string> = {
    ok: t("Healthy"), warning: t("Warning"), critical: t("Failing"),
    unknown: t("Unknown"), maintenance: t("Maintenance"),
    running: t("Running"), stopped: t("Stopped"), paused: t("Paused"),
    awaiting_approval: t("Awaiting approval"), scheduled: t("Scheduled"),
    verifying: t("Verifying"), succeeded: t("Done"), failed: t("Failed"),
    rolled_back: t("Rolled back"), rejected: t("Rejected"), cancelled: t("Withdrawn"), previewed: t("Preview"),
    handling: t("Being fixed"), waiting: t("Waiting"), needs_operator: t("Needs you"),
    critical_sev: "", high: t("High"), medium: t("Medium"), low: t("Low"),
    healthy: t("Healthy"), suspect: t("Suspect"), down: t("Down"),
    joining: t("Joining"), draining: t("Draining"),
  };
  return <State tone={TONE[state] ?? "plain"}>{children ?? labels[state] ?? state}</State>;
}

export function HealthPill({ health }: { health: Health }) {
  return <Pill state={health} />;
}

export function Meter({ label, ...rest }: { value: number | null | undefined; max: number; label: string }) {
  return <FullMeter id={null} name={label} {...rest} />;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Loading() {
  const t = useT();
  return <div className="empty" data-testid="loading">{t("Loading …")}</div>;
}

export function Dialog(props: { open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; footer?: ReactNode }) {
  return <Sheet id={null} {...props} />;
}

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
 * page to open once a job is approved. `start` answers with the job in preview, as an action
 * with the effect "change" has to. */
export function useJobFlow(after: (job: Job) => string = (job) => `/jobs/${job.id}`) {
  const t = useT();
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
      await api.post(`/api/jobs/${job.id}/approve`, { fingerprint: job.fingerprint });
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
      {job && (
        <>
          <p className="muted small">{t("This happens when you approve. OpsTend checks the result afterwards.")}</p>
          <ol className="steps">
            {job.steps.map((s, i) => (
              <li key={i}><span className="dot">{i + 1}</span><div style={{ whiteSpace: "pre-line" }}>{whole[i] ?? (s.title || s.effect)}</div></li>
            ))}
          </ol>
          {job.reason && <p className="small muted">{t("Reason")}: {job.reason}</p>}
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
  const waits = () => new Error(t("Not changed yet: the job waits under Jobs."));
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
      now.fail(new Error(job ? [job.message, reasonOf(job)].filter(Boolean).join(" ") : t("Approved, still running: see Jobs.")));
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
export function Tabs({ items, current, wrap }: { items: { path: string; label: string; count?: number }[]; current: string; wrap?: boolean }) {
  return <Sides id={null} current={current} wrap={wrap} items={items.map(({ path, label, count }) => ({ key: path, path, name: label, count }))} />;
}
