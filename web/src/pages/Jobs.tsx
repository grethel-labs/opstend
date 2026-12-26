import { useState } from "react";
import { type AuditEntry, type IslandStatus, type Job } from "../api";
import { MovedOut } from "../components/AuditYears";
import { Loading } from "../components/Loading";
import { StartJobs } from "../components/StartJobs";
import { Button, Choice, Link, List, Section, State, Tabs, Text, Waits } from "../elements";
import { useCan, useData, useIsland, useLang, useRoute, useT, useTn, when } from "../lib";
import { Stations, Timeline, type Event } from "../look/drawings";
import { behind, rowState, useStateWord, waits } from "../jobs/way";
import { IslandEntries } from "./Island";
import "./jobs.css";

export { JobDetail } from "./JobDetail";

const FILTERS: Record<string, (j: Job) => boolean> = {
  all: () => true,
  waiting: waits,
  scheduled: (j) => j.state === "scheduled",
  running: (j) => j.state === "running" || j.state === "verifying",
  done: (j) => j.state === "succeeded",
  failed: (j) => j.state === "failed" || j.state === "rolled_back",
};

export function Jobs() {
  const t = useT();
  const { params } = useRoute();
  const tab = params.get("tab") === "log" ? "log" : "jobs";
  const { data: jobs, reload, waiting: unread } = useData<Job[]>("/api/jobs");
  return (
    <>
      <div className="page-head">
        <div><h1>{t("Jobs and log")}</h1>
          <p className="muted">{t("Every change is a job: preview, approval, execution and a check of the result. The log is tamper-evident.")}</p></div>
      </div>
      {/* The number on the first tab moves the second one. */}
      <Waits on={unread} />
      <Tabs id="view" name={t("Jobs and log")} current={tab} items={[{ key: "jobs", path: "/jobs", name: t("Jobs"), count: jobs?.length }, { key: "log", path: "/jobs?tab=log", name: t("Log") }]} />
      {tab === "log" ? <Log /> : <JobList jobs={jobs} reload={reload} />}
    </>
  );
}

function JobList({ jobs, reload }: { jobs: Job[] | null | undefined; reload: () => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const word = useStateWord();
  const canAct = useCan("operator");
  const blocked = useIsland();
  const [filter, setFilter] = useState("all");
  const [starting, setStarting] = useState<string | "all" | null>(null);
  const all = jobs ?? [];
  const waiting = all.filter(waits);
  // What waits for a person stands on top.
  const shown = [...waiting, ...all.filter((j) => !waits(j))].filter(FILTERS[filter]);
  const start = async (which: string) => { setStarting(which); return { ok: true, waits: "confirmation" } as const; };
  const names: Record<string, string> = {
    all: t("All"), waiting: t("Waits for you"), scheduled: t("Scheduled"), running: t("Running"), done: t("Done"), failed: t("Failed"),
  };
  return (
    <>
      {canAct && waiting.length > 0 && (
        <div className="row between" data-testid="start-all">
          <span className="muted small">{tn("{count} job is waiting.", "{count} jobs are waiting.", waiting.length, { count: waiting.length })}</span>
          <Button id="start-all" name={t("Run all waiting jobs …")} look="primary" icon="check" effect="change" disabled={blocked ?? false} onPress={() => start("all")} />
        </div>
      )}
      {all.length > 0 && (
        <Choice id="filter" name={t("Show")} labelHidden look="chips" effect="look" value={filter} onChange={setFilter}
          options={Object.keys(FILTERS).map((key) => ({ value: key, name: `${names[key]} ${all.filter(FILTERS[key]).length}` }))} />
      )}
      <Section id="all" name={t("Jobs")} title={null} flush>
        {!jobs ? <Loading /> : (
          <List id="jobs" name={t("Jobs")} items={shown} idOf={(j) => j.id} nameOf={(j) => j.title} stateOf={(j) => rowState(j.state)}
            empty={all.length === 0 ? t("No jobs yet.") : t("No job is here.")}>
            {(j) => (
              <div className={waits(j) ? "job waits" : "job"}>
                <div className="job-when"><b>{when(j.updated_at, lang)}</b><span className="muted small">{j.requested_by}</span></div>
                <div className="job-what">
                  <Link id={`jobs/${j.id}/open`} name={j.title} to={`/jobs/${j.id}`} />
                  <span className="muted small">{tn("{count} step", "{count} steps", j.steps.length)} · {j.target}</span>
                  {j.message && <span className="small muted job-message" data-testid="job-message" title={j.message}>{j.message}</span>}
                </div>
                <div className="job-way">
                  <State tone={word(j.state).tone}>{word(j.state).word}</State>
                  <Stations done={behind(j.state)} total={4} label={t("Way of the job")} />
                </div>
                {canAct && waits(j) && (
                  <div className="job-end">
                    <Button id={`jobs/${j.id}/run`} name={t("Run …")} effect="change" disabled={blocked ?? false} onPress={() => start(j.id)} />
                  </div>
                )}
              </div>
            )}
          </List>
        )}
      </Section>
      <StartJobs only={starting && starting !== "all" ? starting : undefined} open={starting !== null} onClose={() => setStarting(null)} onDone={reload} />
    </>
  );
}

/** Who did it: OpsTend and its policy by themselves, everyone else is a person. */
const BY_ITSELF = ["opstend", "system", "policy"];

function Log() {
  const t = useT();
  const lang = useLang();
  const { data: log } = useData<AuditEntry[]>("/api/events?limit=200");
  const { data: island } = useData<IslandStatus>("/api/island");
  const events: Event[] = (log ?? []).map((e) => {
    const what = String(e.detail.title || e.detail.effect || e.action);
    return {
      key: String(e.seq), name: what, when: new Date(e.at).toLocaleString(lang),
      by: BY_ITSELF.includes(e.actor) ? "opstend" : "person",
      note: `${e.actor} · ${e.action} · ${e.target}`,
      state: { tone: e.outcome === "ok" ? "ok" : "bad", word: e.outcome },
      to: e.job_id ? { id: `log/${e.seq}`, path: `/jobs/${e.job_id}` } : undefined,
    };
  });
  return (
    <>
      {island && island.history.length > 0 && (
        <Section id="island-history" name={t("What nodes did while cut off")} flush>
          <IslandEntries entries={island.history.slice(0, 20)} nodes />
        </Section>
      )}
      <MovedOut id="log/moved-out" />
      <Section id="log" name={t("Log")} title={null}>
        {!log ? <Loading /> : events.length === 0 ? <Text id="log/none" name={t("Log")} quiet>{t("Nothing in the log yet.")}</Text>
          : <Timeline label={t("Log")} events={events} />}
      </Section>
    </>
  );
}
