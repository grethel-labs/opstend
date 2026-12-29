// What waits for a person, what runs, what needs a look, and the rest of the fleet at a glance
// (docs/design-look.md, section 7, and docs/design-element-system.md, section 11).
import { useContext, useLayoutEffect, useRef, type ReactNode } from "react";
import { api, type AuditEntry, type Guest, type Host, type Insight, type Job, type Service } from "../api";
import { FirstStepsHint } from "../components/FirstSteps";
import { Icon } from "../components/Icon";
import { moodFor, type FleetState } from "../components/mascot/status";
import { Loading } from "../components/Loading";
import { Pill } from "../components/Pill";
import { useJobFlow } from "../components/jobFlow";
import { BigFact, Button, Fact, Facts, Link, List, Meter, Section, State, Text, Waits, type Tone } from "../elements";
import { behind, rowState, useStateWord } from "../jobs/way";
import { clock, gb, go, OverviewContext, useCan, useData, useLang, useSession, useT, useTn, inMyTime } from "../lib";
import { Stations } from "../look/drawings";
import { enter } from "../look/motion";
import { Typed } from "../look/Typed";
import { OnGround } from "../look/zorec/Figure";
import { MachineBox } from "./systems/box";
import { byUrgency, hostState } from "./systems/words";
import type { OwnBackupState } from "./OwnBackup";
import { OwnLag, type Lag } from "../components/OwnLag";
import "./operations.css";

export type Incident = { id: string; target: string; title: string; detail: string; severity: string; state: string; job_id: string | null };
export type Overview = Omit<FleetState, "incidents" | "unhealthy" | "decisions" | "working"> & {
  incidents: Incident[]; unhealthy: Service[]; decisions: Job[]; working: Job[];
  counts: Record<string, number>;
  capacity: { cpu_cores: number; memory_mb: number; memory_used_mb: number; disk_gb: number; disk_used_gb: number; measured: number };
  sites: { name: string; hosts: number; ok: number; workloads: number; stale: number }[];
  insights: Insight[]; activity: AuditEntry[];
  /** How far OpsTend lags behind its releases; null before the first look. */
  own_update?: Lag | null;
  /** Applications to look at without hurry: a restore test that restored the data but did not start the application. */
  app_insights?: { id: string; workload: string; title: string; detail: string; severity: string }[];
  cluster: { role: string; term: number; leader: string | null; voters: string[]; nodes: number; quorum?: boolean };
};
export type WebApp = {
  id: string; name: string; kind: string; state: string; url: string | null; local_url: string | null;
  sign_in: boolean; site: string | null; host_name: string | null; host_down: boolean;
};

/** How many machines the fleet's picture shows; the rest stands on the Systems page. */
const MACHINES = 8;

export function Operations() {
  const t = useT();
  const { session } = useSession();
  const data = useContext(OverviewContext) as Overview | null;
  const { data: own, waiting: unanswered } = useData<OwnBackupState>(useCan("admin") ? "/api/disaster" : null, ["tick"]);
  const flow = useJobFlow();
  if (!data) return <Loading />;
  const c = data.counts;

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow">{session.site} · {t("whole fleet")}</div>
          <h1>{t("Operations")}</h1>
        </div>
        <div className="row">
          {session.demo && <span className="pill info plain">{t("Demo with example data")}</span>}
          <Link id="ops/topology" name={t("Open topology")} to="/network/topology" look="plain" icon="map" />
        </div>
      </div>

      <Hello data={data} />

      <Waiting decisions={data.decisions} flow={flow} />

      {/* Without a majority this node may show an older state; do not judge from it. */}
      <Waits on={unanswered} />
      {own && data.cluster.quorum !== false && (!own.kit || own.stale) && (
        <div className="banner warn" role="status">
          <Icon name="alert" />
          <span>{own.kit ? t("OpsTend's own backup is out of date.") : t("OpsTend itself has no backup yet: if the controllers are lost, it cannot be restored.")}</span>
          <Link id="ops/own-backup" name={own.kit ? t("Look at it") : t("Set it up")} to="/settings?tab=recovery" look="plain" small />
        </div>
      )}
      <FirstStepsHint />
      <OwnLag lag={data.own_update} />

      {data.working.length > 0 && <Working jobs={data.working} />}
      <Attention data={data} flow={flow} />
      <Fleet />
      <Services />

      <div className="grid cols-4">
        <BigFact id="ops/count/hosts" name={t("Hosts")} value={String(c.hosts)} hint={t("{hosts_ok} healthy", { hosts_ok: c.hosts_ok })} onOpen={() => go("/infra")} />
        <BigFact id="ops/count/guests" name={t("VMs and containers")} value={String(c.guests)} hint={t("{guests_running} running", { guests_running: c.guests_running })} onOpen={() => go("/infra?tab=guests")} />
        <BigFact id="ops/count/security" name={t("Security")} value={String(c.findings_high)} hint={t("important findings")} onOpen={() => go("/security")} />
        <BigFact id="ops/count/updates" name={t("Updates")} value={String(c.updates)} hint={t("{updates_security} security", { updates_security: c.updates_security })} onOpen={() => go("/updates")} />
      </div>

      <div className="grid split">
        <div className="grid">
          <Sites sites={data.sites} />
          <Activity entries={data.activity} />
        </div>
        <div className="grid">
          <Capacity capacity={data.capacity} />
          <Control cluster={data.cluster} />
        </div>
      </div>
      {flow.dialog}
    </>
  );
}

/** Open incidents, and failing services that no incident reports already. */
export function troubles(data: Overview): Problem[] {
  const incidents = data.incidents.filter((i) => i.state !== "resolved");
  return [
    ...incidents.map((i) => ({ id: `incident-${i.id}`, name: i.title, incident: i })),
    ...data.unhealthy.filter((s) => !incidents.some((i) => i.target === `service/${s.id}`)).map((s) => ({ id: `service-${s.id}`, name: s.name, service: s })),
  ];
}

/** Zorec says in one sentence how things stand. */
function Hello({ data }: { data: Overview }) {
  const tn = useTn();
  const t = useT();
  const { session } = useSession();
  const open = troubles(data).length;
  const waiting = data.decisions.length;
  const said = [
    waiting ? tn("{count} job waits for you.", "{count} jobs wait for you.", waiting) : t("Nothing waits for you."),
    open ? tn("{count} thing needs a look.", "{count} things need a look.", open) : t("Everything else is calm."),
  ].join(" ");
  return (
    <Text id="ops/hello" name={t("How things stand")} value={said}>
      <div className="ops-hello">
        <OnGround mood={moodFor(data, false).mood} size={96} />
        <div className="ops-bubble">
          <span className="muted small">{session.site}</span>
          <span className="ops-say"><Typed text={said} /></span>
        </div>
      </div>
    </Text>
  );
}

/** The notes: each a job only a person can approve. */
function Waiting({ decisions, flow }: { decisions: Job[]; flow: ReturnType<typeof useJobFlow> }) {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  return (
    <Section id="ops/waits-box" name={t("Pending decisions")} action={<span className="pill plain">{decisions.length}</span>}>
      <List id="ops/waits" name={t("Pending decisions")} items={decisions} idOf={(j) => j.id} nameOf={(j) => j.title} stateOf={(j) => rowState(j.state)} empty={t("Nothing is waiting for you.")}>
        {(j) => (
          <Note place={decisions.indexOf(j)}>
            <div className="row between">
              <h3>{j.title}</h3>
              <State tone="warn">{j.requested_by === "zorec" ? t("Suggested by Zorec") : t("Your approval")}</State>
            </div>
            {j.reason && <p className="small">{inMyTime(j.reason, lang)}</p>}
            <Stations done={behind(j.state)} total={4} label={t("Way of the job")} />
            <div className="row">
              <Link id={`ops/waits/${j.id}/details`} name={t("Review details")} to={`/jobs/${j.id}`} look="plain" small />
              {canAct && (
                <Button id={`ops/waits/${j.id}/approve`} name={t("Approve …")} look="primary" small icon="check" effect="change" by="person"
                  disabled={flow.blocked ?? false} onPress={() => flow.start(async () => j)} />
              )}
            </div>
          </Note>
        )}
      </List>
    </Section>
  );
}

/** One note comes after the other, 50 ms apart; with less movement they are simply there. */
function Note({ place, children }: { place: number; children: ReactNode }) {
  const node = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { enter(node.current!, "note"); }, []);
  return <div ref={node} className="item ops-note" style={{ "--i": place } as object}>{children}</div>;
}

function Working({ jobs }: { jobs: Job[] }) {
  const t = useT();
  const lang = useLang();
  const word = useStateWord();
  return (
    <Section id="ops/working-box" name={t("Zorec is working on")} flush>
      <List id="ops/working" name={t("Zorec is working on")} items={jobs} idOf={(j) => j.id} nameOf={(j) => j.title} stateOf={(j) => rowState(j.state)}>
        {(j) => (
          <div className="item">
            <div className="row between"><Link id={`ops/working/${j.id}/open`} name={j.title} to={`/jobs/${j.id}`} /><State tone={word(j.state).tone}>{word(j.state).word}</State></div>
            <span className="muted small">{j.not_before ? t("Starts in the maintenance window {tolocalestring_lang}", { tolocalestring_lang: new Date(j.not_before).toLocaleString(lang) }) : inMyTime(j.reason, lang)}</span>
            <Stations done={behind(j.state)} total={4} label={t("Way of the job")} />
          </div>
        )}
      </List>
    </Section>
  );
}

export type Problem = { id: string; name: string; incident?: Incident; service?: Service };

/** What is not in order: incidents, failing services and what the network shows. */
function Attention({ data, flow }: { data: Overview; flow: ReturnType<typeof useJobFlow> }) {
  const lang = useLang();
  const t = useT();
  const canAct = useCan("operator");
  const problems = troubles(data);
  return (
    <>
      <Section id="ops/incidents-box" name={t("Incidents")} action={<span className="pill plain">{problems.length}</span>} flush>
        <List id="ops/incidents" name={t("Incidents")} items={problems} idOf={(p) => p.id.replace(/[^\w-]+/g, "-")} nameOf={(p) => p.name}
          stateOf={(p) => (p.incident?.severity === "low" ? "warning" : "problem")} empty={t("No incidents. Everything runs.")}>
          {(p) => {
            if (p.incident) {
              const i = p.incident;
              return (
                <div className={`item sev-stripe ${i.severity}`}>
                  <div className="row between"><span className="title">{i.title}</span><Pill state={i.state} /></div>
                  <span className="muted small">{inMyTime(i.detail, lang)}</span>
                  {i.job_id && <div><Link id={`ops/incidents/${p.id}/job`} name={i.state === "waiting" ? t("Review details") : t("Follow the check")} to={`/jobs/${i.job_id}`} look={i.state === "waiting" ? "primary" : "plain"} small /></div>}
                </div>
              );
            }
            const s = p.service!;
            return (
              <div className="item sev-stripe high">
                <div className="row between">
                  <span className="title">{s.workload_id ? <Link id={`ops/incidents/${p.id}/open`} name={s.name} to={`/apps/${s.workload_id}`} /> : s.name}</span>
                  <Pill state={s.health} />
                </div>
                <span className="muted small">{s.detail || s.description}</span>
              </div>
            );
          }}
        </List>
      </Section>

      {(data.app_insights?.length ?? 0) > 0 && (
        <Section id="ops/app-insights-box" name={t("Insights")} sub={t("Nothing to do right away")} flush>
          <List id="ops/app-insights" name={t("Insights")} items={data.app_insights!} idOf={(i) => i.id.replace(/[^\w-]+/g, "-")} nameOf={(i) => i.title}>
            {(i) => (
              <div className={`item sev-stripe ${i.severity}`} data-testid="app-insight">
                <Link id={`ops/app-insights/${i.id.replace(/[^\w-]+/g, "-")}/open`} name={i.title} to={`/apps/${i.workload}`} />
                <span className="muted small">{inMyTime(i.detail, lang)}</span>
              </div>
            )}
          </List>
        </Section>
      )}

      <Section id="ops/insights-box" name={t("Network insights")} sub={t("Found across network sources, Proxmox and Linux")}
        action={<Link id="ops/network" name={t("See all")} to="/network" />} flush>
        <List id="ops/insights" name={t("Network insights")} items={data.insights} idOf={(i) => i.id.replace(/[^\w-]+/g, "-")} nameOf={(i) => i.title}
          empty={t("Nothing unusual.")}>
          {(i) => (
            <div className={`item sev-stripe ${i.severity}`}>
              <div className="row between"><span className="title">{i.title}</span><Pill state={i.severity} /></div>
              <span className="muted small">{inMyTime(i.detail, lang)}</span>
              {i.fix?.unavailable && <span className="small"><b>{t("Not possible from OpsTend yet:")}</b> {i.fix.unavailable}</span>}
              {i.fix && canAct && !i.fix.unavailable && (
                <div><Button id={`ops/insights/${i.id.replace(/[^\w-]+/g, "-")}/fix`} name={i.fix.summary} small effect="change" call="POST /api/network/insights/{}/fix" disabled={flow.blocked ?? false}
                  onPress={() => flow.start(() => api.post<Job>(`/api/network/insights/${i.id}/fix`))} /></div>
              )}
            </div>
          )}
        </List>
      </Section>
    </>
  );
}

/** The machines as boxes with what runs on them, the ones with a problem first. */
export function Fleet({ id = "ops/fleet" }: { id?: string }) {
  const t = useT();
  const tn = useTn();
  const { data: hosts } = useData<Host[]>("/api/hosts");
  const { data: guests } = useData<Guest[]>("/api/guests");
  const shown = [...(hosts ?? [])].sort(byUrgency).slice(0, MACHINES);
  const left = (hosts?.length ?? 0) - shown.length;
  return (
    <Section id={id} name={t("Your fleet")} action={<Link id={`${id}/all`} name={t("All systems")} to="/infra" />}>
      {!hosts || !guests ? <Loading /> : (
        <>
          <List id={`${id}/hosts`} name={t("Hosts")} items={shown} idOf={(h) => h.id} nameOf={(h) => h.name} stateOf={hostState} empty={t("No hosts yet.")}>
            {(h) => <MachineBox id={`${id}/hosts/${h.id}/box`} host={h} guests={guests.filter((g) => g.host_id === h.id)} room={6} rest={`/hosts/${encodeURIComponent(h.id)}`} linked />}
          </List>
          {left > 0 && <p className="muted small">{tn("{count} more host on the Systems page.", "{count} more hosts on the Systems page.", left)}</p>}
        </>
      )}
    </Section>
  );
}

const STATE_TONE: Record<string, Tone> = { running: "ok", deploying: "info", failed: "bad", stopped: "plain", paused: "warn" };

/** Every service with a web interface of its own, and where to open it. */
export function Services() {
  const t = useT();
  const word = useStateWord();
  const { data } = useData<WebApp[]>("/api/web-apps", ["tick", "job"]);
  const states: Record<string, string> = { running: t("Running"), deploying: t("Setting up"), failed: t("Failed"), stopped: t("Stopped"), paused: t("Paused") };
  return (
    <Section id="ops/services-box" name={t("Open a service")} sub={t("Services with a web interface of their own")} flush>
      {!data ? <Loading /> : (
        <div className="ops-services">
          <List id="ops/services" name={t("Open a service")} items={data} idOf={(a) => a.id.replace(/[^\w-]+/g, "-")} nameOf={(a) => a.name}
            stateOf={(a) => (a.host_down || a.state === "failed" ? "problem" : a.state === "running" ? "ok" : "off")}
            empty={t("No service with a web interface yet.")}>
            {(a) => {
              const id = `ops/services/${a.id.replace(/[^\w-]+/g, "-")}`;
              return (
                <div className="item">
                  <div className="row between">
                    <span className="title">{a.name}</span>
                    {a.host_down ? <State tone="bad">{t("Host not reachable")}</State>
                      : <State tone={STATE_TONE[a.state] ?? word(a.state).tone}>{states[a.state] ?? a.state}</State>}
                  </div>
                  {a.url && <div className="ops-address"><Link id={`${id}/public`} name={`${a.name}: ${a.url}`} href={a.url}>{a.url}</Link>{a.sign_in && <span className="muted small"> · {t("asks you to sign in")}</span>}</div>}
                  {a.local_url && <div className="ops-address"><Link id={`${id}/local`} name={`${a.name}: ${a.local_url}`} href={a.local_url}>{a.local_url}</Link><span className="muted small"> · {t("in your network")}</span></div>}
                  {a.host_name && <span className="muted small">{a.host_name}</span>}
                </div>
              );
            }}
          </List>
        </div>
      )}
    </Section>
  );
}

function Sites({ sites }: { sites: Overview["sites"] }) {
  const t = useT();
  return (
    <Section id="ops/sites-box" name={t("Sites")} sub={t("Reachability and workload")} flush>
      <List id="ops/sites" name={t("Sites")} items={sites} idOf={(s) => s.name.replace(/[^\w-]+/g, "-")} nameOf={(s) => s.name} stateOf={(s) => (s.ok === s.hosts && !s.stale ? "ok" : "warning")}>
        {(s) => (
          <div className="item">
            <div className="row between">
              <Link id={`ops/sites/${s.name.replace(/[^\w-]+/g, "-")}/open`} name={s.name} to={`/infra?site=${encodeURIComponent(s.name)}`} />
              <Pill state={s.ok === s.hosts && !s.stale ? "ok" : "warning"} />
            </div>
            <span className="muted small num">
              {s.ok} / {s.hosts} {t("reachable")} · {t("Workloads")} {s.workloads}{s.stale > 0 && ` · ${t("{s_stale} with stale data", { s_stale: s.stale })}`}
            </span>
          </div>
        )}
      </List>
    </Section>
  );
}

function Activity({ entries }: { entries: AuditEntry[] }) {
  const t = useT();
  const lang = useLang();
  return (
    <Section id="ops/activity" name={t("Recent activity")} action={<Link id="ops/log" name={t("Log")} to="/jobs?tab=log" />} flush>
      <List id="ops/activity/entries" name={t("Recent activity")} items={entries} idOf={(e) => String(e.seq)} nameOf={(e) => String(e.detail.title ?? e.detail.effect ?? e.action)} empty={t("No entries yet.")}>
        {(e) => (
          <div className="item small">
            <div className="row between"><b>{String(e.detail.title ?? e.detail.effect ?? e.action)}</b><span className="muted num">{clock(e.at, lang)}</span></div>
            <span className="muted">{e.actor} · {e.target}{e.outcome !== "ok" ? ` · ${e.outcome}` : ""}</span>
          </div>
        )}
      </List>
    </Section>
  );
}

function Capacity({ capacity }: { capacity: Overview["capacity"] }) {
  const t = useT();
  const tn = useTn();
  return (
    <Section id="ops/capacity" name={t("Capacity")} sub={tn("{capacity_measured} host with current measurements", "{capacity_measured} hosts with current measurements", capacity.measured, { capacity_measured: capacity.measured })}>
      <div className="stack">
        <div className="row between"><span>{t("Memory")}</span><b className="num">{gb(capacity.memory_used_mb)} / {gb(capacity.memory_mb)}</b></div>
        <Meter id="ops/capacity/memory" name={t("Memory")} value={capacity.memory_used_mb} max={capacity.memory_mb} />
        <div className="row between"><span>{t("Local storage")}</span><b className="num">{capacity.disk_used_gb} / {capacity.disk_gb} GB</b></div>
        <Meter id="ops/capacity/storage" name={t("Storage")} value={capacity.disk_used_gb} max={capacity.disk_gb} />
        <div className="muted small">{tn("{count} CPU core in total", "{count} CPU cores in total", capacity.cpu_cores)}</div>
      </div>
    </Section>
  );
}

function Control({ cluster }: { cluster: Overview["cluster"] }) {
  const t = useT();
  return (
    <Section id="ops/control" name={t("Control plane")}>
      <Facts>
        <Fact id="ops/control/node" name={t("This node")} value={cluster.role}><Pill state={cluster.role === "leader" ? "ok" : "unknown"}>{cluster.role}</Pill></Fact>
        <Fact id="ops/control/voters" name="Voter" value={String(cluster.voters.length)} />
        <Fact id="ops/control/nodes" name={t("Nodes")} value={String(cluster.nodes)} />
      </Facts>
      <Link id="ops/control/open" name={t("View roles and failover")} to="/cluster" />
    </Section>
  );
}
