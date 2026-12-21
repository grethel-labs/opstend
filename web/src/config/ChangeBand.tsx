import type { Job } from "../api";
import { href, useT, useTn } from "../lib";

/** The band on top of the tab: how many changes wait, Apply and Discard; once applied, the job's
 * state until it is over. It never says "applied" before the job succeeded. */
export function ChangeBand({ count, changes, job, canApply, busy, onApply, onDiscard, onClose }: {
  count: number; changes: string[]; job: Job | null; canApply: boolean; busy: boolean;
  onApply: () => void; onDiscard: () => void; onClose: () => void;
}) {
  const t = useT();
  const tn = useTn();
  if (count === 0 && !job) return null;
  const states: Record<string, [string, string]> = {
    previewed: ["", t("Prepared, not approved yet. Open the job to approve it, or apply again.")],
    awaiting_approval: ["warn", t("Waits for approval. Nothing has changed yet.")],
    scheduled: ["", t("Approved, waits for its time. Nothing has changed yet.")],
    running: ["", t("Being applied: first on a copy of the data, then on the application.")],
    verifying: ["", t("Being applied: the checks run.")],
    succeeded: ["ok", t("Applied. The application runs with the new values.")],
    failed: ["warn", t("Did not work; the application runs as before. Your changes are still here.")],
    rolled_back: ["warn", t("Taken back; the application runs as before. Your changes are still here.")],
    rejected: ["warn", t("Rejected; nothing changed. Your changes are still here.")],
    cancelled: ["warn", t("Cancelled; nothing changed. Your changes are still here.")],
  };
  const [tone, text] = job ? states[job.state] ?? ["", job.state] : ["", ""];
  const over = job && ["succeeded", "failed", "rolled_back", "rejected", "cancelled"].includes(job.state);
  return (
    <div className={`cfg-band banner ${tone}`} role="status" data-testid="cfg-band">
      <div className="stack">
        {job && <span>{text} <a href={href(`/jobs/${job.id}`)}>{t("Open the job")}</a></span>}
        {count > 0 && <b>{tn("{count} change is not applied yet.", "{count} changes are not applied yet.", count)}</b>}
        {changes.length > 0 && <ul className="cfg-changes small" data-testid="cfg-changes">{changes.map((c) => <li key={c}>{c}</li>)}</ul>}
        {count > 0 && <span className="small">{t("Applying makes one job: a backup, the change on a copy of the data, then on the application, with the way back.")}</span>}
      </div>
      <div className="row">
        {count > 0 && canApply && <button type="button" className="btn primary" disabled={busy} onClick={onApply}>{t("Apply")}</button>}
        {count > 0 && <button type="button" className="btn" onClick={onDiscard}>{t("Discard")}</button>}
        {over && count === 0 && <button type="button" className="btn ghost" onClick={onClose}>{t("Close")}</button>}
      </div>
    </div>
  );
}
