import { useState } from "react";
import { api } from "../api";
import type { Versions } from "../components/AppVersions";
import { ReviewAgain } from "../components/ReviewAgain";
import { Loading } from "../components/Loading";
import { Button, Field, Link, List, Section, State, Table, type ActionResult, type Tone } from "../elements";
import { useCan, useData, useLang, useT, when } from "../lib";
import { Stations } from "../look/drawings";
import type { Review, ReviewStep } from "./types";
import "./shop.css";

const TONE: Record<ReviewStep["state"], Tone> = { todo: "plain", running: "info", ok: "ok", changed: "info", attention: "warn", failed: "bad", skipped: "plain" };

/** Zorec's report of one review: what to decide on top, the six steps as stations,
 * then what each step found, the probes, an adapter change and what Zorec was allowed. */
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
  if (!r) return error ? <div className="empty">{error}</div> : <Loading />;

  const act = async (call: () => Promise<unknown>): Promise<ActionResult> => {
    setProblem(null);
    try { await call(); reload(); return { ok: true }; } catch (e) {
      const reason = String((e as Error).message);
      setProblem(reason);
      return { ok: false, reason };
    }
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
  const decides = !!planned || held || r.state === "waits";

  const takeover = (
    <Section id="takeover" name={t("Takeover")} sub={planned && r.scheduled_for ? t("Planned for {when}", { when: when(r.scheduled_for, lang) }) : undefined} data-waits={decides ? "" : undefined}>
      <div className="row">
        {canAct && (planned || held) && <Button id="takeover/now" name={t("Take over now")} look="primary" effect="change" by="person" onPress={() => plan({ action: "now" })} />}
        {canAct && (planned || held) && <Button id="takeover/move" name={t("Move")} effect="look" onPress={() => setMoving(!moving)} />}
        {canAct && planned && <Button id="takeover/hold" name={t("Hold")} effect="change" by="person" onPress={() => plan({ action: "hold" })} />}
        {isAdmin && r.state === "waits" && !held && <Button id="takeover/approve" name={t("Approve the takeover")} look="primary" effect="change" by="person" onPress={() => act(() => api.post(`${path}/approve`, {}))} />}
        {canAct && (r.state === "running" || r.state === "passed" || r.state === "waits") && <Button id="takeover/cancel" name={t("Cancel the review")} look="quiet" effect="change" by="person" onPress={() => act(() => api.post(`${path}/cancel`, {}))} />}
      </div>
      {moving && (
        <div className="row">
          <Field id="takeover/time" name={t("New time")} type="datetime-local" value={at} onChange={setAt} />
          <Button id="takeover/move-it" name={t("Move the takeover")} effect="change" by="person" disabled={!at && t("New time")}
            onPress={async () => { const done = await plan({ action: "move", at: new Date(at).toISOString() }); setMoving(false); return done; }} />
        </div>
      )}
      {!planned && !held && r.state !== "waits" && <p className="muted small">{t("Nothing to decide here.")}</p>}
    </Section>
  );

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="review/back" name={workload} to={`/apps/${encodeURIComponent(workload)}`} look="text" /></div>
          <h1>{t("Zorec's report")}: {r.from_version} → {r.to_version}</h1>
          <p className="muted">{r.model ? t("Reviewed with {model}.", { model: r.model }) : t("No model read or tried anything; the fixed checks decided.")}</p>
        </div>
        <State tone={r.state === "passed" || r.state === "taken_over" ? "ok" : r.state === "failed" || r.state === "taken_back" ? "bad" : r.state === "waits" ? "warn" : "plain"}>{verdict[r.state]}</State>
      </div>
      {problem && <div className="banner warn small">{problem}</div>}
      {r.note && <div className="banner small">{r.note}</div>}
      {r.reasons.map((x) => <div key={x.text} className="banner warn small">{x.text}</div>)}
      {again && <ReviewAgain workload={workload} cancelled={again} canAct={canAct} onStarted={() => { reload(); reloadVersions(); }} />}
      {decides && takeover}

      <Section id="way" name={t("What was done")} flush>
        <div className="body">
          <Stations done={r.steps.filter((x) => x.state !== "todo" && x.state !== "running").length} total={r.steps.length} label={t("Steps done: {done} of {total}", { done: r.steps.filter((x) => x.state !== "todo" && x.state !== "running").length, total: r.steps.length })} />
        </div>
        <List id="way/steps" name={t("What was done")} items={r.steps} idOf={(s) => String(s.n)} nameOf={(s) => names[s.name]}>
          {(s) => (
            <div className="review-step" data-testid="review-step" data-state={s.state}>
              <span className="dot">{s.n}</span>
              <div>
                <b>{names[s.name]}</b> <State tone={TONE[s.state]}>{states[s.state]}</State>
                {s.findings.map((f) => <div key={f.text} className={`small ${f.level === "info" ? "muted" : ""}`}>{f.level === "blocker" ? "✗ " : f.level === "attention" ? "! " : ""}{f.text}</div>)}
              </div>
            </div>
          )}
        </List>
      </Section>

      {r.probes.length > 0 && (
        <Section id="probes" name={t("Probes")} sub={t("Each ran on the copy and, read-only, on the running version.")} flush>
          <Table id="probes/list" name={t("Probes")} items={r.probes} idOf={(p) => `${p.kind}-${p.target}-${r.probes.slice(0, r.probes.indexOf(p)).filter((x) => x.kind === p.kind && x.target === p.target).length}`} nameOf={(p) => `${p.kind} ${p.target}`}
            columns={[
              { key: "probe", name: t("Probe"), cell: (p) => <span data-testid="review-probe"><b>{p.kind}</b> <span className="mono">{p.target}</span><span className="sub">{p.detail}</span></span> },
              { key: "running", name: t("Running version"), cell: (p) => (p.ok_running === null ? "–" : p.ok_running ? "✓" : "✗") },
              { key: "copy", name: t("Copy"), cell: (p) => (p.ok_copy ? "✓" : "✗") },
            ]} />
        </Section>
      )}

      {r.adapter && (
        <Section id="adapter" name={t("Adapter change")} sub={t("Version {version}, draft {n} of 3", { version: r.adapter.version, n: r.adapter.drafts })}>
          <pre className="mono small review-diff" data-testid="adapter-diff">{r.adapter.diff.join("\n")}</pre>
        </Section>
      )}

      {!decides && takeover}

      <Section id="allowed" name={t("What Zorec was allowed")}>
        <p className="small muted">{t("Release notes, logs and pages of the application were read as data only. Zorec chose probes from fixed kinds and ran them against a copy; it never touched what runs, never reached outside the copy's seal and could not approve an update without a trial.")}</p>
      </Section>
    </>
  );
}
