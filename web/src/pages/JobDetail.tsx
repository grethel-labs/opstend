import { useState } from "react";
import { api, type AuditEntry, type Job } from "../api";
import { useProof } from "../components/ApprovalProof";
import { Diagnosis } from "../components/Diagnosis";
import { PanelResult } from "../components/Panel";
import { waitsAt } from "../components/firewallWaits";
import { MovedOut } from "../components/AuditYears";
import { Loading } from "../components/Loading";
import { useWholeValues } from "../components/jobFlow";
import { Button, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { go, useCan, useData, useIsland, useLang, useT, useTn, when, inMyTime } from "../lib";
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

type EndPreview = {
  running: string[]; takes_back: string[]; stays: string[]; not_started: string[];
  wait_seconds: number; ended_by: string; fingerprint: string;
  how: "none" | "stops" | "protected" | "unable" | "leftover";
};

/** End a running job: first what it leaves behind, then a person says so (#839). */
function EndJob({ job, blocked, done }: { job: Job; blocked: string | null; done: () => void }) {
  const t = useT();
  const tn = useTn();
  const [said, setSaid] = useState<EndPreview | null>(null);
  const at = `/api/jobs/${encodeURIComponent(job.id)}/end`;
  async function look(): Promise<ActionResult> {
    try {
      setSaid(await api.get<EndPreview>(at));
      return { ok: true };
    } catch (e) {
      return { ok: false, reason: String((e as Error).message) };
    }
  }
  async function end(): Promise<ActionResult> {
    try {
      await api.post(at, { fingerprint: said?.fingerprint });
      setSaid(null);
      done();
      return { ok: true, job: job.id };
    } catch (e) {
      setSaid(null);
      return { ok: false, reason: String((e as Error).message) };
    }
  }
  const minutes = Math.max(1, Math.ceil((said?.wait_seconds ?? 0) / 60));
  const lists: [string, string[]][] = said ? [
    [t("Under way now"), said.running],
    [t("Will be taken back"), said.takes_back],
    [t("Stays as it is"), said.stays],
    [t("Will not start"), said.not_started],
  ] : [];
  return (
    <div className="job-note" data-testid="end">
      <Text id="end" name={t("End this job")}>
        {blocked ?? t("You see first what it leaves behind.")}
      </Text>
      {said && (
        <div className="job-end" data-testid="end-preview">
          {lists.filter(([, items]) => items.length > 0).map(([name, items]) => (
            <div key={name}><b>{name}</b><ul>{items.map((item, i) => <li key={i} className="job-end-step">{item}</li>)}</ul></div>
          ))}
          {said.how === "stops" && <p>{t("The command under way on a machine is stopped, and the job ends shortly.")}</p>}
          {said.how === "protected" && (
            <p>{tn("This step must not be cut off halfway. The job ends once it is done, at the latest in {minutes} minute, and its target stays taken until then.", "This step must not be cut off halfway. The job ends once it is done, at the latest in {minutes} minutes, and its target stays taken until then.", minutes, { minutes })}</p>
          )}
          {said.how === "unable" && (
            <p>{tn("The machine cannot stop the command under way. The job ends once it is done, at the latest in {minutes} minute, and its target stays taken until then.", "The machine cannot stop the command under way. The job ends once it is done, at the latest in {minutes} minutes, and its target stays taken until then.", minutes, { minutes })}</p>
          )}
          {said.how === "leftover" && <p>{t("A command from before the restart may still be running on a machine. The target stays taken until it is gone.")}</p>}
          <p className="small muted">{t("What another system is doing by itself (a task on Proxmox, an update on another node) is not stopped.")}</p>
          {said.ended_by && said.how !== "leftover" && <p>{t("Ending it again stops the taking back.")}</p>}
          {said.ended_by && said.how === "leftover" && <p><b>{t("Ending it again frees the target now. The old command may still be running, and a new one may get in its way.")}</b></p>}
        </div>
      )}
      <div className="row">
        {said === null ? (
          <Button id="end/look" name={t("End job …")} effect="look" call="GET /api/jobs/{}/end" disabled={blocked ?? false} onPress={look} />
        ) : (
          <>
            <Button id="end/keep" name={t("Let it run")} effect="look" onPress={async () => { setSaid(null); return { ok: true }; }} />
            <Button id="end/confirm" name={!said.ended_by ? t("End it now") : said.how === "leftover" ? t("Free the target anyway") : t("Stop taking back")} look="primary" effect="change" by="person" call="POST /api/jobs/{}/end" disabled={blocked ?? false} onPress={end} />
          </>
        )}
      </div>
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

/** Prepares the update of these hosts again: a new rollout, which waits for its approval as
 * any other. Not offered while one for them is open already. */
function PrepareAgain({ hosts, blocked }: { hosts: string[]; blocked: string | null }) {
  const t = useT();
  const { data: open } = useData<Job[]>("/api/jobs?open=true");
  if (!open || open.some((o) => o.steps.some((s) => s.action === "host.patch" && hosts.includes(String(s.params.host))))) return null;
  async function prepare(): Promise<ActionResult> {
    try {
      const made = await api.post<Job>("/api/rollouts", { targets: hosts });
      go(`/jobs/${made.id}`);
      return { ok: true, job: made.id };
    } catch (e) {
      return { ok: false, reason: String((e as Error).message) };
    }
  }
  return (
    <div className="row">
      <Button id="job/prepare-again" name={t("Prepare the update again")} icon="refresh" effect="change" disabled={blocked ?? false} onPress={prepare} />
    </div>
  );
}

export function JobDetail({ id }: { id: string }) {
  const t = useT();
  const lang = useLang();
  const word = useStateWord();
  const canAct = useCan("operator");
  const blocked = useIsland();
  const { data, reload } = useData<{ job: Job; events: AuditEntry[]; waits_for_computer?: boolean }>(`/api/jobs/${encodeURIComponent(id)}`);
  const [error, setError] = useState<string | null>(null);
  const whole = useWholeValues(data?.job ?? null);
  const proof = useProof("decide/proof", data?.job ?? null);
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
      await api.post(`/api/jobs/${j.id}/${kind}`, kind === "approve" ? { fingerprint: j.fingerprint, ...proof.body } : { reason: "" });
      proof.forget();
      reload();
      return { ok: true, job: j.id };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const underWay = ["running", "verifying"].includes(j.state);
  const heldUp = j.state === "failed" && j.steps.some((s) => Array.isArray(s.output?.in_the_way));
  // A host update refused because applications came since, which a person prepares again.
  const came = ["failed", "rolled_back"].includes(j.state) && j.steps.some((s) => Array.isArray(s.output?.apps_came));
  const unpatched = came ? [...new Set(j.steps.filter((s) => s.action === "host.patch" && s.state !== "done").map((s) => String(s.params.host)))] : [];
  // A restart that waits for other work, or that the computer refused (#972).
  const restart = j.steps.length === 1 && j.steps[0].action === "host.reboot" && !j.steps[0].params.anyway
    && (Boolean(data.waits_for_computer) || (j.state === "failed" && Boolean(j.steps[0].output?.refused_by_computer)));
  // A start offered after an end for lack of memory, which found too little.
  const short = j.state === "failed" && j.steps.length === 1 && j.steps[0].params.fits !== undefined;
  async function anyway(what: "update" | "restart" | "start"): Promise<ActionResult> {
    try {
      const made = what === "update"
        ? await api.post<Job>(`/api/jobs/${j.id}/update-anyway`, {})
        : what === "restart"
          ? await api.post<Job>(`/api/jobs/${j.id}/restart-anyway`, {})
          : await api.post<Job>(`/api/jobs/${j.id}/start-anyway`, {});
      go(`/jobs/${made.id}`);
      return { ok: true, job: made.id };
    } catch (e) {
      return { ok: false, reason: String((e as Error).message) };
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
          {proof.fields}
          <div className="row">
            {!byPolicy && <Button id="decide/reject" name={t("Reject")} effect="change" by="person" call="POST /api/jobs/{}/reject" disabled={blocked ?? false} onPress={() => act("reject")} />}
            <Button id="decide/approve" name={t("Approve")} look={byPolicy ? "plain" : "primary"} icon="check" effect="change" by="person" call="POST /api/jobs/{}/approve" disabled={blocked ?? false} onPress={() => act("approve")} />
          </div>
        </div>
      )}
      {canAct && underWay && <EndJob job={j} blocked={blocked} done={reload} />}
      {canAct && heldUp && (
        <div className="job-note" data-testid="anyway">
          <Text id="anyway" name={t("Running jobs held up this update")}>
            {blocked ?? t("You can end exactly those jobs and update. It is a job of its own, which you approve after seeing what it does.")}
          </Text>
          <div className="row">
            <Button id="anyway/prepare" name={t("Update anyway …")} effect="change" by="person" call="POST /api/jobs/{}/update-anyway" disabled={blocked ?? false} onPress={() => anyway("update")} />
          </div>
        </div>
      )}
      {canAct && unpatched.length > 0 && <PrepareAgain hosts={unpatched} blocked={blocked} />}
      {canAct && restart && (
        <div className="job-note" data-testid="restart-anyway">
          <Text id="restart-anyway" name={t("Restart without waiting")}>
            {blocked ?? t("You can restart this computer although something still works on it. It is a job of its own, which you approve after seeing what it cuts off.")}
          </Text>
          <div className="row">
            <Button id="restart-anyway/prepare" name={t("Restart anyway …")} effect="change" by="person" call="POST /api/jobs/{}/restart-anyway" disabled={blocked ?? false} onPress={() => anyway("restart")} />
          </div>
        </div>
      )}
      {canAct && short && (
        <div className="job-note" data-testid="start-anyway">
          <Text id="start-anyway" name={t("Start without the memory check")}>
            {blocked ?? t("You can start it although the check found too little memory. It is a job of its own, for this one start.")}
          </Text>
          <div className="row">
            <Button id="start-anyway/prepare" name={t("Start all the same …")} effect="change" by="person" call="POST /api/jobs/{}/start-anyway" disabled={blocked ?? false} onPress={() => anyway("start")} />
          </div>
        </div>
      )}
      {["failed", "rolled_back"].includes(j.state) && <Diagnosis id="why" title={t("Why did this fail?")} path={`/api/diagnose/jobs/${encodeURIComponent(j.id)}`}
        there={j.target.startsWith("workload/") ? { to: `/apps/${encodeURIComponent(j.target.slice(9))}`, name: t("Open the application") } : undefined} />}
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
          {j.reason && <p className="small muted job-reason">{t("Reason")}: {inMyTime(j.reason, lang)}</p>}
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
          {events.length === 0 && <MovedOut id="job/moved-out" />}
          <div className="small muted job-print">{t("Preview fingerprint")}: <span className="mono">{j.fingerprint}</span></div>
        </Section>
      </div>
    </>
  );
}
