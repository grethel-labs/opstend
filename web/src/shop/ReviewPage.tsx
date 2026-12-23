import { useState } from "react";
import { api } from "../api";
import type { Versions } from "../components/AppVersions";
import { ReviewAgain } from "../components/ReviewAgain";
import { Card, Empty, Loading, Pill } from "../components/ui";
import { href, useCan, useData, useLang, useT, when } from "../lib";
import type { Review, ReviewStep } from "./types";

const TONE: Record<ReviewStep["state"], string> = { todo: "", running: "info", ok: "ok", changed: "info", attention: "warn", failed: "bad", skipped: "" };

/** Zorec's report of one review: six steps, probes, an adapter change and the plan. */
export function ReviewPage({ workload, review: id }: { workload: string; review: string }) {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const path = `/api/workloads/${encodeURIComponent(workload)}/reviews/${encodeURIComponent(id)}`;
  const { data: r, error, reload } = useData<Review>(path, ["job", "workload", "update_review"]);
  // Only a cancelled review of a version still offered can be started again.
  const { data: versions, reload: reloadVersions } = useData<Versions>(r?.state === "cancelled" ? `/api/workloads/${encodeURIComponent(workload)}/updates` : null, ["job", "workload", "update_review"]);
  const [problem, setProblem] = useState<string | null>(null);
  const [at, setAt] = useState("");
  const [moving, setMoving] = useState(false);
  if (!r) return error ? <Card><Empty>{error}</Empty></Card> : <Loading />;

  const act = async (call: () => Promise<unknown>) => {
    setProblem(null);
    try { await call(); reload(); } catch (e) { setProblem(String((e as Error).message)); }
  };
  const plan = (body: { action: "now" | "move" | "hold"; at?: string }) => act(() => api.post(`${path}/plan`, body));
  const names: Record<ReviewStep["name"], string> = {
    found: t("Found"), notes: t("Release notes"), function: t("Function"), security: t("Security"), adapter: t("Adapter"), plan: t("Plan"),
  };
  const states: Record<ReviewStep["state"], string> = {
    todo: t("Not yet"), running: t("Running"), ok: t("In order"), changed: t("Changed"), attention: t("Look at this"), failed: t("Failed"), skipped: t("Skipped"),
  };
  const verdict: Record<Review["state"], string> = {
    running: t("Under review"), passed: t("Passed"), waits: t("Waits for you"), failed: t("Failed"), taken_over: t("Taken over"), taken_back: t("Taken back"), cancelled: t("Cancelled"),
  };
  const held = r.reasons.length > 0 && r.reasons.every((x) => x.kind === "held");
  const planned = r.state === "passed" && r.scheduled_for;
  const again = r.state === "cancelled" ? versions?.cancelled?.find((c) => c.review === r.id) : undefined;

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href(`/apps/${encodeURIComponent(workload)}`)}>{workload}</a></div>
          <h1>{t("Zorec's report")}: {r.from_version} → {r.to_version}</h1>
          <p className="muted">{r.model ? t("Reviewed with {model}.", { model: r.model }) : t("No model read or tried anything; the fixed checks decided.")}</p>
        </div>
        <Pill state={r.state === "passed" || r.state === "taken_over" ? "ok" : r.state === "failed" || r.state === "taken_back" ? "failed" : r.state === "waits" ? "warning" : "unknown"}>{verdict[r.state]}</Pill>
      </div>
      {problem && <div className="banner warn small">{problem}</div>}
      {r.note && <div className="banner small">{r.note}</div>}
      {r.reasons.map((x) => <div key={x.text} className="banner warn small">{x.text}</div>)}
      {again && <ReviewAgain workload={workload} cancelled={again} canAct={canAct} onStarted={() => { reload(); reloadVersions(); }} />}

      <Card title={t("What was done")}>
        <ol className="steps">
          {r.steps.map((s) => (
            <li key={s.n} data-testid="review-step" data-state={s.state}>
              <span className="dot">{s.n}</span>
              <div>
                <b>{names[s.name]}</b> <span className={`pill plain ${TONE[s.state]}`}>{states[s.state]}</span>
                {s.findings.map((f) => <div key={f.text} className={`small ${f.level === "info" ? "muted" : ""}`}>{f.level === "blocker" ? "✗ " : f.level === "attention" ? "! " : ""}{f.text}</div>)}
              </div>
            </li>
          ))}
        </ol>
      </Card>

      {r.probes.length > 0 && (
        <Card title={t("Probes")} sub={t("Each ran on the copy and, read-only, on the running version.")} flush>
          <div className="table-wrap" tabIndex={0}><table>
            <thead><tr><th>{t("Probe")}</th><th>{t("Running version")}</th><th>{t("Copy")}</th></tr></thead>
            <tbody>{r.probes.map((p, i) => (
              <tr key={i} data-testid="review-probe"><td><b>{p.kind}</b> <span className="mono">{p.target}</span><span className="sub">{p.detail}</span></td>
                <td>{p.ok_running === null ? "–" : p.ok_running ? "✓" : "✗"}</td><td>{p.ok_copy ? "✓" : "✗"}</td></tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}

      {r.adapter && (
        <Card title={t("Adapter change")} sub={t("Version {version}, draft {n} of 3", { version: r.adapter.version, n: r.adapter.drafts })}>
          <pre className="mono small" data-testid="adapter-diff">{r.adapter.diff.join("\n")}</pre>
        </Card>
      )}

      <Card title={t("Takeover")} sub={planned && r.scheduled_for ? t("Planned for {when}", { when: when(r.scheduled_for, lang) }) : undefined}>
        <div className="row">
          {canAct && (planned || held) && <button className="btn primary" onClick={() => void plan({ action: "now" })}>{t("Take over now")}</button>}
          {canAct && (planned || held) && <button className="btn" onClick={() => setMoving(!moving)}>{t("Move")}</button>}
          {canAct && planned && <button className="btn" onClick={() => void plan({ action: "hold" })}>{t("Hold")}</button>}
          {isAdmin && r.state === "waits" && !held && <button className="btn primary" onClick={() => void act(() => api.post(`${path}/approve`, {}))}>{t("Approve the takeover")}</button>}
          {canAct && (r.state === "running" || r.state === "passed" || r.state === "waits") && <button className="btn ghost" onClick={() => void act(() => api.post(`${path}/cancel`, {}))}>{t("Cancel the review")}</button>}
        </div>
        {moving && (
          <div className="row">
            <label className="lbl">{t("New time")}<input className="field" type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} /></label>
            <button className="btn" disabled={!at} onClick={() => void plan({ action: "move", at: new Date(at).toISOString() }).then(() => setMoving(false))}>{t("Move the takeover")}</button>
          </div>
        )}
        {!planned && !held && r.state !== "waits" && <p className="muted small">{t("Nothing to decide here.")}</p>}
      </Card>

      <Card title={t("What Zorec was allowed")}>
        <p className="small muted">{t("Release notes, logs and pages of the application were read as data only. Zorec chose probes from fixed kinds and ran them against a copy; it never touched what runs, never reached outside the copy's seal and could not approve an update without a trial.")}</p>
      </Card>
    </>
  );
}
