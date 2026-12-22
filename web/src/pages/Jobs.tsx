import { useState } from "react";
import { api, type AuditEntry, type IslandStatus, type Job } from "../api";
import { Icon } from "../components/Icon";
import { PanelResult } from "../components/Panel";
import { StartJobs } from "../components/StartJobs";
import { Card, Empty, Loading, Pill, Tabs } from "../components/ui";
import { go, href, useCan, useData, useIsland, useLang, useRoute, useT, useTn, when } from "../lib";
import { IslandEntries } from "./Island";

export function Jobs() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { params } = useRoute();
  const tab = params.get("tab") ?? "jobs";
  const { data: jobs, reload } = useData<Job[]>("/api/jobs");
  const canAct = useCan("operator");
  const blocked = useIsland();
  const [starting, setStarting] = useState<string | "all" | null>(null);
  const waits = (j: Job) => j.state === "awaiting_approval" || (j.state === "scheduled" && j.not_before !== null && new Date(j.not_before) > new Date());
  const waiting = (jobs ?? []).filter(waits);
  const { data: log } = useData<AuditEntry[]>(tab === "log" ? "/api/events?limit=200" : null);
  const { data: island } = useData<IslandStatus>(tab === "log" ? "/api/island" : null);
  return (
    <>
      <div className="page-head">
        <div><h1>{t("Jobs and log")}</h1>
          <p className="muted">{t("Every change is a job: preview, approval, execution and a check of the result. The log is tamper-evident.")}</p></div>
      </div>
      {tab !== "log" && canAct && waiting.length > 0 && (
        <div className="row between" data-testid="start-all">
          <span className="muted small">{tn("{count} job is waiting.", "{count} jobs are waiting.", waiting.length, { count: waiting.length })}</span>
          <button className="btn primary" disabled={blocked !== null} title={blocked ?? undefined} onClick={() => setStarting("all")}><Icon name="check" />{t("Run all waiting jobs …")}</button>
        </div>
      )}
      <Tabs current={tab === "log" ? "/jobs?tab=log" : "/jobs"} items={[{ path: "/jobs", label: t("Jobs"), count: jobs?.length }, { path: "/jobs?tab=log", label: t("Log") }]} />
      {tab === "log" && island && island.history.length > 0 && (
        <Card title={t("What nodes did while cut off")} flush>
          <IslandEntries entries={island.history.slice(0, 20)} nodes />
        </Card>
      )}
      {tab === "log" ? (
        <Card flush>
          {!log ? <Loading /> : (
            <div className="table-wrap" tabIndex={0}><table>
              <thead><tr><th>{t("Time")}</th><th>{t("Who")}</th><th>{t("What")}</th><th>{t("Target")}</th><th>{t("Outcome")}</th></tr></thead>
              <tbody>{log.map((e) => (
                <tr key={e.seq} className={e.job_id ? "link" : ""} onClick={() => e.job_id && go(`/jobs/${e.job_id}`)}>
                  <td className="num small">{new Date(e.at).toLocaleString(lang)}</td><td>{e.actor}</td>
                  <td>{String(e.detail.title ?? e.detail.effect ?? e.action)}<span className="sub mono">{e.action}</span></td>
                  <td className="mono small">{e.target}</td><td><Pill state={e.outcome === "ok" ? "ok" : "failed"}>{e.outcome}</Pill></td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      ) : (
        <Card flush>
          {!jobs ? <Loading /> : jobs.length === 0 ? <Empty>{t("No jobs yet.")}</Empty> : (
            <div className="table-wrap" tabIndex={0}><table>
              <thead><tr><th>{t("Job")}</th><th className="hide-sm">{t("By")}</th><th className="hide-sm">{t("Updated")}</th><th>{t("State")}</th>{canAct && <th></th>}</tr></thead>
              <tbody>{jobs.map((j) => (
                <tr key={j.id} className="link" onClick={() => go(`/jobs/${j.id}`)}>
                  <td><b>{j.title}</b><span className="sub">{tn("{count} step", "{count} steps", j.steps.length)} · {j.target}</span>
                    {j.message && <span className="sub job-message" data-testid="job-message" title={j.message}>{j.message}</span>}</td>
                  <td className="hide-sm">{j.requested_by}</td><td className="hide-sm small">{when(j.updated_at, lang)}</td><td><Pill state={j.state} /></td>
                  {canAct && <td>{waits(j) && <button className="btn" disabled={blocked !== null} onClick={(e) => { e.stopPropagation(); setStarting(j.id); }}>{t("Run …")}</button>}</td>}
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      )}
      <StartJobs only={starting && starting !== "all" ? starting : undefined} open={starting !== null} onClose={() => setStarting(null)} onDone={reload} />
    </>
  );
}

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

export function JobDetail({ id }: { id: string }) {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const blocked = useIsland();
  const { data, reload } = useData<{ job: Job; events: AuditEntry[] }>(`/api/jobs/${encodeURIComponent(id)}`);
  const [error, setError] = useState<string | null>(null);
  if (!data) return <Loading />;
  const j = data.job;
  const assessment = j.state === "succeeded" ? j.steps.find((step) =>
    step.action === "adapter.assess" && step.output?.complete === true && step.output?.blocked === false &&
    typeof step.output?.adapter_revision === "string" && typeof step.params.adapter === "string" && typeof step.params.host === "string"
  ) : undefined;
  const installQuery = assessment ? new URLSearchParams({ assessment: j.id, host: String(assessment.params.host) }) : null;
  async function act(kind: "approve" | "reject") {
    setError(null);
    try {
      await api.post(`/api/jobs/${j.id}/${kind}`, kind === "approve" ? { fingerprint: j.fingerprint } : { reason: "" });
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  // A job withdrawn or rejected never ran its steps: say so, not "pending".
  const ended = j.state === "cancelled" || j.state === "rejected";
  const dot = (s: string) => ({ done: "done", running: "running", failed: "failed", rolled_back: "failed" }[s] ?? "");
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/jobs")}>{t("Jobs")}</a> · {j.target}</div>
          <h1>{j.title}</h1>
          <p className="muted">{t("Requested by")} {j.requested_by} · {when(j.created_at, lang)}{j.approved_by ? ` · ${t("approved by")} ${j.approved_by}` : ""}{j.moved_by ? ` · ${t("moved by")} ${j.moved_by}` : ""}</p>
        </div>
        <div className="row wrap">
          {canAct && installQuery && <a className="btn" href={href(`/apps/install/${encodeURIComponent(String(assessment?.params.adapter))}?${installQuery}`)}>{t("Install with this assessment")}</a>}
          <Pill state={j.state} />
        </div>
      </div>
      {error && <div className="banner warn">{error}</div>}
      {j.message && <div className={`banner${["failed", "rolled_back", "rejected"].includes(j.state) ? " warn" : ""}`}>{j.message}</div>}
      {j.state === "awaiting_approval" && canAct && (
        <Card>
          <div className="row between">
            <span>{blocked ?? t("Review the steps. After approval OpsTend runs them and reads the result back.")}</span>
            <fieldset className="row bare" disabled={blocked !== null} title={blocked ?? undefined}>
              <button className="btn" onClick={() => act("reject")}>{t("Reject")}</button>
              <button className="btn primary" onClick={() => act("approve")}><Icon name="check" />{t("Approve")}</button>
            </fieldset>
          </div>
        </Card>
      )}
      {j.state === "scheduled" && j.approved_by === "policy" && canAct && (
        <Card>
          <div className="row between">
            <span>{blocked ?? t("The policy approved this job, so the kill switch holds it. Approve it yourself to let it run anyway.")}</span>
            <fieldset className="row bare" disabled={blocked !== null} title={blocked ?? undefined}>
              <button className="btn" onClick={() => act("approve")}><Icon name="check" />{t("Approve")}</button>
            </fieldset>
          </div>
        </Card>
      )}
      <div className="grid split">
        <Card title={t("Steps")}>
          <ol className="steps">
            {j.steps.map((s, i) => (
              <li key={i}>
                <span className={`dot ${dot(s.state)}`}>{s.state === "done" ? "✓" : i + 1}</span>
                <div>
                  <b>{s.title || s.effect}</b>
                  {s.title && s.effect && s.title !== s.effect && <div className="muted small">{s.effect}</div>}
                  <div className="small muted"><span className="mono">{s.action}</span> · <Pill state={s.state === "done" ? "succeeded" : s.state}>{s.state === "pending" && ended ? t("Not run") : undefined}</Pill></div>
                  {s.error && <div className="banner warn small" style={{ marginTop: 6 }}>{s.error}</div>}
                  {typeof s.output?.summary === "string" && <p className="muted small">{s.output.summary}</p>}
                  {typeof s.output?.output === "string" && <pre className="cmdout" aria-label={t("Output")}>{s.output.output}</pre>}
                  {typeof s.output?.reboot_waits === "string" && s.output.reboot_waits && <div className="muted small" data-testid="reboot-waits">{s.output.reboot_waits}</div>}
                  {Array.isArray(s.output?.attempts) && (s.output.attempts as { text: string }[]).map((x, i) => (
                    <p key={i} className="muted small" data-testid="attempt">{x.text}</p>
                  ))}
                  <TrialContainers output={s.output} />
                  {s.action === "panel.action" && s.state === "done" && s.output && <PanelResult job={j} output={s.output} />}
                </div>
              </li>
            ))}
          </ol>
          {j.reason && <p className="small muted" style={{ marginTop: 12 }}>{t("Reason")}: {j.reason}</p>}
        </Card>
        <Card title={t("History")} flush>
          {data.events.length === 0 && <Empty>–</Empty>}
          {data.events.map((e) => (
            <div key={e.seq} className="item small">
              <div className="row between"><b>{e.action}</b><span className="muted num">{new Date(e.at).toLocaleTimeString(lang)}</span></div>
              <span className="muted">{e.actor}{e.outcome !== "ok" ? ` · ${e.outcome}` : ""}</span>
            </div>
          ))}
          <div className="item small muted">{t("Preview fingerprint")}: <span className="mono">{j.fingerprint}</span></div>
        </Card>
      </div>
    </>
  );
}
