import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Link } from "../elements";
import { useTn, useT } from "../lib";
import type { Use } from "./model";

const WAITING = new Set(["previewed", "awaiting_approval"]);

/** After a subscription entry changed: the jobs that adjust the applications using it (`jobs: [id]`
 * of PUT, DELETE and sync). Somebody who may see jobs gets a link to each; a person without that
 * right gets the count and the names of their applications, never a link they could not open. */
export function JobsLine({ base, ids, canSeeJobs, uses, holder }: { base: string; ids: string[]; canSeeJobs: boolean; uses: Use[]; holder?: string | null }) {
  const t = useT();
  const tn = useTn();
  const [jobs, setJobs] = useState<Job[] | null>(null);
  useEffect(() => {
    if (!canSeeJobs || ids.length === 0) return;
    let live = true;
    Promise.all(ids.map((id) => api.get<{ job: Job }>(`/api/jobs/${encodeURIComponent(id)}`).then((r) => r.job, () => null)))
      .then((found) => { if (live) setJobs(found.filter((j): j is Job => j !== null)); });
    return () => { live = false; };
  }, [ids.join(","), canSeeJobs]);
  if (ids.length === 0) return null;

  const nameOf = (job: Job) => {
    const id = job.target.startsWith("workload/") ? job.target.slice("workload/".length) : job.target;
    return uses.find((u) => u.workload === id)?.name ?? id;
  };
  if (!canSeeJobs) {
    // The jobs are not readable here; the holder's applications stand for them only when their
    // number is the number of jobs, else names would be said that no job changes.
    const all = [...new Set(uses.filter((u) => !holder || u.holder === holder).map((u) => u.name))];
    const names = all.length === ids.length ? all : [];
    const follow = tn("{count} application follows once an operator or administrator approves the change",
      "{count} applications follow once an operator or administrator approves the change", ids.length);
    return (
      <div className="banner small" data-testid="sub-jobs" role="status">
        {follow}{names.length > 0 && <>: {names.join(", ")}</>}. {t("Until then they keep the value they have.")}
      </div>
    );
  }
  // Said as it is: a job that waits is not adjusting anything yet.
  const waiting = (jobs ?? []).filter((j) => WAITING.has(j.state)).length;
  const allWait = jobs !== null && jobs.length > 0 && waiting === jobs.length;
  const waits = waiting > 0 && !allWait;
  const count = jobs === null
    ? tn("{count} application gets the new value through a job", "{count} applications get the new value through jobs", ids.length)
    : allWait
      ? tn("{count} application follows once its job is approved", "{count} applications follow once their jobs are approved", ids.length)
      : tn("{count} application is being adjusted", "{count} applications are being adjusted", ids.length);
  return (
    <div className="banner small stack" data-testid="sub-jobs" role="status">
      {jobs && jobs.length === 1 ? (
        <span>{count}: <Link id={`${base}/job/${encodeURIComponent(jobs[0].id)}`} name={nameOf(jobs[0])} to={`/jobs/${jobs[0].id}`} /></span>
      ) : (
        <>
          <span>{count}:</span>
          <ul className="sub-used">{(jobs ?? []).map((j) => <li key={j.id}><Link id={`${base}/job/${encodeURIComponent(j.id)}`} name={nameOf(j)} to={`/jobs/${j.id}`} /></li>)}</ul>
        </>
      )}
      {(waits || allWait) && <span>{waits ? t("Some jobs wait for approval; until then those applications keep the value they have.") : t("Until then they keep the value they have.")}</span>}
    </div>
  );
}
