import { useState } from "react";
import { api, type AuditEntry, type Job } from "../api";
import { PanelResult } from "../components/Panel";
import { waitsAt } from "../components/firewallWaits";
import { Loading } from "../components/Loading";
import { useWholeValues } from "../components/jobFlow";
import { Button, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { useCan, useData, useIsland, useLang, useT, when } from "../lib";
import { Timeline, type Event } from "../look/drawings";
import { JobWay } from "../jobs/JobWay";
import { rowState, useStateWord } from "../jobs/way";
import "./jobs.css";

type TrialContainer = { service: string; status?: string; exit?: number; restarts?: number; oom?: boolean; memory_mb?: number | null; log?: string };

/** What a failed step kept of a copy that did not work: every container that stopped or
 * restarted, with its exit code, the memory flag and the last lines of its log. */
function TrialContainers({ output }: { output?: Record<string, unknown> }) {
  const t = useT();
  const trial = output?.trial as { containers?: TrialContainer[] } | undefined;
  const containers = Array.isArray(trial?.containers) ? trial.containers : [];
  if (containers.length === 0) return null;
  return (
    <div className="trial" data-testid="trial-containers">
      <div className="small"><b>{t("What stopped on the copy")}</b></div>
      {containers.map((c) => (
        <details key={c.service} open={containers.length === 1}>
          <summary className="small">
            <span className="mono">{c.service}</span>
            {c.status !== undefined && <> · {c.status === "running" ? t("running") : t("Stopped")}</>}
            {c.exit !== undefined && <> · {t("exit code {code}", { code: c.exit })}</>}
            {c.restarts ? <> · {t("restarts: {count}", { count: c.restarts })}</> : null}
            {c.oom && <> · <b>{c.memory_mb ? t("out of memory (limit {limit} MB)", { limit: c.memory_mb }) : t("out of memory")}</b></>}
          </summary>
          {c.log ? <pre className="cmdout" aria-label={t("Last log lines")}>{c.log}</pre> : <div className="muted small">{t("The container wrote nothing to its log.")}</div>}
        </details>
      ))}
    </div>
  );
}

/** Steps have no id of their own: the action, numbered when it comes twice. */
function keyed(steps: Job["steps"]) {
  const seen = new Map<string, number>();
  return steps.map((step, place) => {
    const nth = (seen.get(step.action) ?? 0) + 1;
    seen.set(step.action, nth);
    return { step, number: place + 1, key: nth === 1 ? step.action : `${step.action}-${nth}` };
  });
}

export function JobDetail({ id }: { id: string }) {
  const t = useT();
  const lang = useLang();
  const word = useStateWord();
  const canAct = useCan("operator");
  const blocked = useIsland();
  const { data, reload } = useData<{ job: Job; events: AuditEntry[] }>(`/api/jobs/${encodeURIComponent(id)}`);
  const [error, setError] = useState<string | null>(null);
  const whole = useWholeValues(data?.job ?? null);
  if (!data) return <Loading />;
  const j = data.job;
  const assessment = j.state === "succeeded" ? j.steps.find((step) =>
    step.action === "adapter.assess" && step.output?.complete === true && step.output?.blocked === false &&
    typeof step.output?.adapter_revision === "string" && typeof step.params.adapter === "string" && typeof step.params.host === "string"
  ) : undefined;
  const installQuery = assessment ? new URLSearchParams({ assessment: j.id, host: String(assessment.params.host) }) : null;
  async function act(kind: "approve" | "reject"): Promise<ActionResult> {
    setError(null);
    try {
      await api.post(`/api/jobs/${j.id}/${kind}`, kind === "approve" ? { fingerprint: j.fingerprint } : { reason: "" });
      reload();
      return { ok: true, job: j.id };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const waits = ["running", "verifying"].includes(j.state) ? waitsAt(j) : null;
  // A job withdrawn or rejected never ran its steps: say so, not "pending".
  const ended = j.state === "cancelled" || j.state === "rejected";
  const byPolicy = j.state === "scheduled" && j.approved_by === "policy";
  const events: Event[] = [...data.events].reverse().map((e) => ({
    key: String(e.seq), name: e.action, when: new Date(e.at).toLocaleTimeString(lang),
    by: ["opstend", "system", "policy"].includes(e.actor) ? "opstend" : "person",
    note: e.outcome === "ok" ? e.actor : `${e.actor} · ${e.outcome}`,
  }));
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="back" name={t("Jobs")} to="/jobs" /> · {j.target}</div>
          <h1>{j.title}</h1>
          <p className="muted">{t("Requested by")} {j.requested_by} · {when(j.created_at, lang)}{j.drafted_by === "zorec" && <> · <span data-testid="job-drafted">{t("Prepared by Zorec")}</span></>}{j.approved_by ? ` · ${t("approved by")} ${j.approved_by}` : ""}{j.moved_by ? ` · ${t("moved by")} ${j.moved_by}` : ""}</p>
        </div>
        <div className="row wrap">
          {canAct && installQuery && <Link id="install" name={t("Install with this assessment")} look="plain" to={`/apps/install/${encodeURIComponent(String(assessment?.params.adapter))}?${installQuery}`} />}
          <State tone={word(j.state).tone}>{word(j.state).word}</State>
        </div>
      </div>
      {error && <div className="banner warn">{error}</div>}
      {j.message && <div className={`banner${["failed", "rolled_back", "rejected"].includes(j.state) ? " warn" : ""}`}>{j.message}</div>}
      {waits && <div className="row"><Link id="confirm-access" name={t("Go to “I can get in”")} look="primary" to={waits} /></div>}
      <Section id="way" name={t("Way of the job")} title={null}>
        <JobWay job={j} events={data.events} />
      </Section>
      {canAct && (j.state === "awaiting_approval" || byPolicy) && (
        <div className="job-note" data-testid="decide">
          <Text id="decide" name={t("Waits for you")}>
            {blocked ?? (byPolicy ? t("The policy approved this job, so the kill switch holds it. Approve it yourself to let it run anyway.")
              : t("Review the steps. After approval OpsTend runs them and reads the result back."))}
          </Text>
          <div className="row">
            {!byPolicy && <Button id="decide/reject" name={t("Reject")} effect="change" by="person" call="POST /api/jobs/{}/reject" disabled={blocked ?? false} onPress={() => act("reject")} />}
            <Button id="decide/approve" name={t("Approve")} look={byPolicy ? "plain" : "primary"} icon="check" effect="change" by="person" call="POST /api/jobs/{}/approve" disabled={blocked ?? false} onPress={() => act("approve")} />
          </div>
        </div>
      )}
      <div className="grid split">
        <Section id="steps" name={t("Steps")}>
          <List id="steps/list" name={t("Steps")} items={keyed(j.steps)} idOf={(s) => s.key} nameOf={(s) => s.step.title || s.step.effect} stateOf={(s) => rowState(s.step.state === "done" ? "succeeded" : s.step.state)}>
            {({ step: s, number }) => (
              <div className="job-step">
                <span className={`job-number ${s.state}`}>{s.state === "done" ? "✓" : number}</span>
                <div className="job-step-what">
                  <b>{whole[number - 1] ?? (s.title || s.effect)}</b>
                  {s.title && s.effect && s.title !== s.effect && <div className="muted small job-step-effect">{s.effect}</div>}
                  <div className="small muted"><span className="mono">{s.action}</span> · <State tone={word(s.state).tone}>{s.state === "pending" && ended ? t("Not run") : word(s.state).word}</State></div>
                  {s.error && <div className="banner warn small">{s.error}</div>}
                  {typeof s.output?.summary === "string" && <p className="muted small">{s.output.summary}</p>}
                  {typeof s.output?.output === "string" && <pre className="cmdout" aria-label={t("Output")}>{s.output.output}</pre>}
                  {typeof s.output?.reboot_waits === "string" && s.output.reboot_waits && <div className="muted small" data-testid="reboot-waits">{s.output.reboot_waits}</div>}
                  {Array.isArray(s.output?.attempts) && (s.output.attempts as { text: string }[]).map((x, i) => (
                    <p key={i} className="muted small" data-testid="attempt">{x.text}</p>
                  ))}
                  <TrialContainers output={s.output} />
                  {s.action === "panel.action" && s.state === "done" && s.output && <PanelResult job={j} output={s.output} />}
                </div>
              </div>
            )}
          </List>
          {j.reason && <p className="small muted job-reason">{t("Reason")}: {j.reason}</p>}
        </Section>
        <Section id="history" name={t("History")}>
          {events.length === 0 ? <div className="empty">–</div>
            : (
            <>
              <Timeline label={`${t("History")} · ${events.length}`} events={events} />
              {/* a drawing is one picture to a screen reader: the events again, one by one */}
              <ul className="sr-only">{events.map((e) => <li key={e.key}>{e.when} · {e.name} · {e.note}</li>)}</ul>
            </>
          )}
          <div className="small muted job-print">{t("Preview fingerprint")}: <span className="mono">{j.fingerprint}</span></div>
        </Section>
      </div>
    </>
  );
}
