import type { Job } from "../api";
import { Link, SaveBand, type ActionResult } from "../elements";
import { useT, useTn } from "../lib";

/** The band of the tab: how many changes wait, Apply and Discard; once applied, the job's
 * state until it is over. It never says "applied" before the job succeeded. */
export function ChangeBand({ count, values, unsent, stays, changes, job, canApply, busy, onApply, onDiscard, onClose }: {
  count: number; values: unknown; unsent: number; stays: (hash: string) => boolean; changes: string[]; job: Job | null; canApply: boolean; busy: boolean;
  onApply: () => Promise<ActionResult>; onDiscard: () => void; onClose: () => void;
}) {
  const t = useT();
  const tn = useTn();
  const states: Record<string, string> = {
    previewed: t("Prepared, not approved yet. Open the job to approve it, or apply again."),
    awaiting_approval: t("Waits for approval. Nothing has changed yet."),
    scheduled: t("Approved, waits for its time. Nothing has changed yet."),
    running: t("Being applied: first on a copy of the data, then on the application."),
    verifying: t("Being applied: the checks run."),
    succeeded: t("Applied. The application runs with the new values."),
    failed: t("Did not work; the application runs as before. Your changes are still here."),
    rolled_back: t("Taken back; the application runs as before. Your changes are still here."),
    rejected: t("Rejected; nothing changed. Your changes are still here."),
    cancelled: t("Cancelled; nothing changed. Your changes are still here."),
  };
  const over = job && ["succeeded", "failed", "rolled_back", "rejected", "cancelled"].includes(job.state);
  return (
    <SaveBand id="config/unsaved" data-testid="cfg-band" changes={count} values={values} unsent={unsent} stays={stays} save={t("Apply")} busy={busy}
      summary={tn("{count} change is not applied yet.", "{count} changes are not applied yet.", count)}
      onSave={canApply ? onApply : undefined} onDiscard={onDiscard} onClose={over && count === 0 ? onClose : undefined}
      status={job ? <span>{states[job.state] ?? job.state} <Link id="config/unsaved/job" name={t("Open the job")} to={`/jobs/${job.id}`} /></span> : undefined}
      details={<>
        {changes.length > 0 && <ul className="cfg-changes small" data-testid="cfg-changes">{changes.map((c) => <li key={c}>{c}</li>)}</ul>}
        <span className="small">{t("Applying makes one job: a backup, the change on a copy of the data, then on the application, with the way back.")}</span>
      </>} />
  );
}
