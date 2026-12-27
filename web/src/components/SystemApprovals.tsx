import { api, type Job } from "../api";
import { Button, List, Section, Text, Waits } from "../elements";
import { useCan, useData, useT } from "../lib";
import { useJobFlow } from "./jobFlow";
import "../pages/jobs.css";

/** Jobs that set up or repair OpsTend's own system services (policy category
 * "system") and wait for an approval: under "Careful", and for a fleet that used
 * the former built-in vulnerability lookup. Each can be looked at and approved here. */
export function SystemApprovals({ always = false }: { always?: boolean }) {
  const t = useT();
  const canApprove = useCan("operator");
  const { data, waiting: unanswered } = useData<Job[]>("/api/jobs?open=true");
  const flow = useJobFlow();
  const waiting = (data ?? []).filter((j) => j.category === "system" && j.state === "awaiting_approval");
  if (!waiting.length && !always) return <Waits on={unanswered} />;
  return (
    <Section id="system-approvals" name={t("System services wait for your approval")} data-testid="system-approvals" data-waits="">
      <Text id="system-approvals/why" name={t("System services wait for your approval")} quiet>
        {t("OpsTend needs these services itself; it sets them up or repairs them only after you approve. Until then it says what is missing, for example since when there is no vulnerability data.")}
      </Text>
      <List id="system-approvals/list" name={t("Jobs")} items={waiting} idOf={(j) => j.id} nameOf={(j) => j.title} empty={t("Nothing waits right now.")}>
        {(j) => (
          <div className="system-row">
            <span>{j.title}</span>
            {canApprove && (
              <Button id={`system-approvals/${j.id}/review`} name={t("Review and approve")} look="primary" effect="change" data-testid="system-approve"
                onPress={() => flow.start(async () => (await api.get<{ job: Job }>(`/api/jobs/${j.id}`)).job)} />
            )}
          </div>
        )}
      </List>
      {flow.dialog}
    </Section>
  );
}
