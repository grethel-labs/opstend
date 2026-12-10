import { api, type Job } from "../api";
import { useCan, useData, useT } from "../lib";
import { useJobFlow } from "./ui";

/** Jobs that set up or repair OpsTend's own system services (policy category
 * "system") and wait for an approval: under "Careful", and for a fleet that used
 * the former built-in vulnerability lookup. Each can be looked at and approved here. */
export function SystemApprovals({ always = false }: { always?: boolean }) {
  const t = useT();
  const canApprove = useCan("operator");
  const { data } = useData<Job[]>("/api/jobs?open=true");
  const flow = useJobFlow();
  const waiting = (data ?? []).filter((j) => j.category === "system" && j.state === "awaiting_approval");
  if (!waiting.length && !always) return null;
  return (
    <div className="banner info stack" data-testid="system-approvals">
      <b>{t("System services wait for your approval")}</b>
      <span className="small">{t("OpsTend needs these services itself; it sets them up or repairs them only after you approve. Until then it says what is missing, for example since when there is no vulnerability data.")}</span>
      {waiting.length === 0 && <span className="small muted">{t("Nothing waits right now.")}</span>}
      {waiting.map((j) => (
        <div key={j.id} className="row between wrap">
          <span>{j.title}</span>
          {canApprove && (
            <button className="btn primary" data-testid="system-approve" onClick={() => flow.start(async () => (await api.get<{ job: Job }>(`/api/jobs/${j.id}`)).job)}>
              {t("Review and approve")}
            </button>
          )}
        </div>
      ))}
      {flow.dialog}
    </div>
  );
}
