// The page of one application: what waits for a person on top, a drawing of where it runs, its
// actions, a drawing of what flows, versions, backups and the past as a line.
import { useState } from "react";
import { api, type Guest, type Job } from "../api";
import { AppCommands, AppSettings, checkTarget, GeneratedSecrets, inPanel } from "../components/AppControls";
import { AppVersions } from "../components/AppVersions";
import { Backups } from "../components/Backups";
import { ConsolePanel } from "../components/ConsolePanel";
import { EmergencyPath } from "../components/EmergencyPath";
import { MoveDialog } from "../components/MoveDialog";
import { PanelView, type Panel } from "../components/Panel";
import { Recovery } from "../components/Recovery";
import { RelocateDialog } from "../components/RelocateDialog";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { ConfigTab } from "../config/ConfigTab";
import { useConfig } from "../config/useConfig";
import { Button, Dialog, Fact, Facts, Link, List, Section, State, Tabs, Text, type ActionResult, type Tone, Waits } from "../elements";
import { behind, useStateWord, waits as waitsForPerson } from "../jobs/way";
import { Diagnosis } from "../components/Diagnosis";
import { go, useCan, useData, useLang, useRoute, useT, when } from "../lib";
import { Flow, HostBox, Stations, Timeline } from "../look/drawings";
import { NetworkEditor } from "./NetworkEditor";
import { discardDraft } from "./discard";
import { paths } from "./paths";
import type { Adapter, Connection, Line, Network, Workload } from "./workload";
import { AppPublicEntries } from "../pages/PublicEntry";
import { AppFirewall } from "./AppFirewall";
import { useConfirm } from "./Confirm";
import { More } from "./More";
import { shopPath } from "./routes";
import "./shop.css";

type Detail = { workload: Workload; isolation: Line[]; guests: Guest[]; jobs: Job[]; adapter: Adapter | null; host: { name: string; address: string } | null; deploy_blocked: boolean; memory_fixed?: boolean;
  ports?: { key: string; service: string; default: number; current: number; chosen: number | null }[]; ports_fixed?: string;
  /** Something of it was ended for lack of memory in the past week. */
  ended?: { at: number; host: string; name: string; limit: boolean } | null;
  /** Installed before OpsTend told it where its SSH clones come from: what can be filled in. */
  clone_address?: Record<string, string> | null };

const MOVES = ["workload.move", "workload.relocate", "workload.relocate_back"];
const WAITING = ["awaiting_approval", "scheduled", "running", "verifying"];
/** For an application that did not install: a newer version of its adapter may be what it needs. */
function NewerAdapter({ id, base, off, onUpdate }: { id: string; base: string; off: string | false | undefined; onUpdate: (version: string) => Promise<ActionResult> }) {
  const t = useT();
  const { data } = useData<{ adapter: { version: string; blocked: string } | null }>(`/api/workloads/${encodeURIComponent(id)}/updates`, []);
  if (!data?.adapter || data.adapter.blocked) return null;
  const version = data.adapter.version;
  return <Button id={`${base}/actions/update-deploy`} name={t("Update and deploy again")} icon="refresh" effect="change" disabled={off} onPress={() => onUpdate(version)} />;
}

/** The one colour of an application's state, on this page. */
const stateTone = (state: string): Tone => (state === "running" ? "ok" : state === "failed" ? "bad" : state === "stopped" || state === "expired" || state === "draft" ? "plain" : "info");
const guestTone = (state: string): Tone => (state === "running" ? "ok" : state === "stopped" ? "plain" : "bad");

/** Who is behind a job: whoever approved it, before that whoever asked. */
const byPerson = (j: Job) => (j.approved_by ? j.approved_by !== "policy" : j.requested_by !== "system");

export function WorkloadDetail({ id }: { id: string }) {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const jobWord = useStateWord();
  const confirm = useConfirm("app-confirm");
  const { data } = useData<Detail>(`/api/workloads/${encodeURIComponent(id)}`);
  // While a move is under way, its job holds the application: a refusal leads to it.
  const holder = data?.jobs.find((j) => ["running", "verifying"].includes(j.state)
    && j.steps.some((s) => MOVES.includes(s.action) && s.params.workload === id))?.id;
  const flow = useJobFlow(undefined, holder);
  const [editNet, setEditNet] = useState(false);
  const [moving, setMoving] = useState(false);
  const [relocating, setRelocating] = useState(false);
  const [net, setNet] = useState<Network | null>(null);
  const [conns, setConns] = useState<Connection[]>([]);
  const { params } = useRoute();
  // The pages the application brings itself (panel): one tab each.
  const { data: panel, waiting: panelUnread } = useData<Panel>(`/api/workloads/${encodeURIComponent(id)}/panel`, []);
  // Settings and secrets: offered when the server has the endpoint (a 404 means a release without it).
  const config = useConfig(id);
  const { data: hosts } = useData<{ id: string; name: string }[]>("/api/hosts", []);
  if (!data) return <Loading />;
  const w = data.workload;
  const base = `apps/${w.id}`;
  const pages = panel?.pages ?? [];
  const hasConfig = config.status === "ok" || config.status === "error";
  const onConfig = hasConfig && params.get("tab") === "config";
  const page = onConfig ? undefined : pages.find((p) => p.id === params.get("tab"));
  const consoleTarget = isAdmin && w.host_id && w.state === "running" && w.services[0]
    ? `container:${w.host_id}:${w.id}-${w.services[0].name}` : null;
  const act = (action: string, extra: Record<string, unknown> = {}) => flow.start(() => api.post<Job>(`/api/workloads/${w.id}/actions`, { action, ...extra }));
  const sandbox = w.environment === "sandbox";
  const sick = w.state === "failed" || w.host_down || w.tests.some((x) => x.ok === false);
  const diagnose = `/api/diagnose/objects/${encodeURIComponent(w.id)}`;
  const leftOn = (g: Guest) => g.kind === "container" && g.host_id !== w.host_id;
  // Planned, never started: Stop, Restart and the checks mean nothing for it.
  const draft = w.state === "draft" && !w.started_at;
  const waitingJob = data.jobs.find((j) => WAITING.includes(j.state));
  const lastJob = waitingJob ?? data.jobs[0];
  const allOk = w.tests.length > 0 && w.tests.every((x) => x.ok);
  const promotable = sandbox && !!w.expires_at && allOk && canAct;
  const listPath = shopPath(sandbox ? "?filter=sandboxes" : "");
  const discard = () => confirm.ask({
    title: t("Discard {name}?", { name: w.name }), say: t("What was planned is removed. Nothing runs that could be lost."), yes: t("Discard"), danger: true,
    run: () => discardDraft(w.id, () => go(listPath)),
  });
  // Something of a person: an approval, a decision, a time they set. A job that only runs is under way.
  const forPerson = draft || promotable || !!w.closed_off || (canAct && !!flow.blocked) || (!!waitingJob && waitsForPerson(waitingJob));
  const off = flow.blocked ?? false;
  const running = ["running", "stopped"].includes(w.state);
  const closable = !w.closed_off && w.services.some((s) => s.ports.some((p) => p.exposure !== "internal")) && ["running", "testing"].includes(w.state);

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id={`${base}/back`} name={t("Applications")} to={listPath} />{data.host ? ` · ${data.host.name}` : ""}</div>
          <h1>{w.name} {sandbox && <span className="env-badge">{t("Sandbox")}</span>}</h1>
          <p className="muted">{data.adapter?.description ?? w.adapter}</p>
        </div>
        {w.host_down ? <State tone="bad">{t("Host is down")}</State> : <State tone={stateTone(w.state)}>{t(w.state)}</State>}
      </div>
      {w.message && <div className={["failed", "rolled_back"].includes(data.jobs[0]?.state ?? "") || w.state === "failed" ? "banner warn" : "banner"}>{w.message}</div>}
      {/* Whether there are tabs, and which, is known once both have answered. */}
      <Waits on={panelUnread || config.status === "loading"} />
      {(pages.length > 0 || hasConfig) && (
        <Tabs id={`${base}/views`} name={w.name} wrap current={onConfig ? "config" : page?.id ?? "main"} items={[
          { key: "main", path: `/apps/${w.id}`, name: t("Overview") },
          ...(hasConfig ? [{ key: "config", path: `/apps/${w.id}?tab=config`, name: t("Settings and secrets") }] : []),
          ...pages.filter((p) => !(hasConfig && p.id === "config")).map((p) => ({ key: p.id, path: `/apps/${w.id}?tab=${p.id}`, name: p.title })),
        ]} />
      )}
      {onConfig ? <ConfigTab workload={w.id} adapter={w.adapter ?? ""} jobs={data.jobs} state={config} />
        : page && panel ? <><PanelView workload={w.id} panel={panel} page={page} start={flow.start} />{flow.dialog}</> : <>
      {(forPerson || !!waitingJob) && (
        <Section id={`${base}/waiting`} name={forPerson ? t("Waits for you") : t("Under way")} data-testid="app-waiting" data-waits={forPerson ? "" : undefined}>
          {w.closed_off && <p data-testid="closed-off">{t("This application is closed off: none of its ports can be reached. It keeps running and keeps its data. Update it, then open it again.")}</p>}
          {canAct && flow.blocked && (
            <div className="row" role="note" data-testid="island-actions">
              <span>{flow.blocked}</span>
              <Link id={`${base}/island`} name={t("Restart on this machine")} to="/island" small look="plain" />
            </div>
          )}
          {waitingJob && !draft && (
            <div className="row">
              <span>{waitingJob.title}</span> <State tone={jobWord(waitingJob.state).tone}>{jobWord(waitingJob.state).word}</State>
              <Link id={`${base}/waiting-job`} name={t("Open the job")} to={`/jobs/${waitingJob.id}`} small look="plain" />
            </div>
          )}
          {canAct && draft && (
            <div className="row" data-testid="draft-actions">
              {lastJob && <Link id={`${base}/job`} name={t("Open the job")} to={`/jobs/${lastJob.id}`} look="plain" />}
              {!waitingJob && <Button id={`${base}/discard`} name={t("Discard")} look="danger" effect="change" onPress={discard} />}
            </div>
          )}
          {waitingJob && <Stations done={behind(waitingJob.state)} total={4} label={t("Way of the job")} />}
          {promotable && <div className="row"><Button id={`${base}/promote`} name={t("Take into operation")} look="primary" effect="change" onPress={() => act("promote")} /></div>}
        </Section>
      )}
      {data.ended && (
        <div className="banner">
          <span>{data.ended.limit
            ? t("Ended at its own memory limit on {host}, {time}.", { host: data.ended.name, time: new Date(data.ended.at * 1000).toLocaleString(lang) })
            : t("Ended on {host} because the machine was out of memory, {time}.", { host: data.ended.name, time: new Date(data.ended.at * 1000).toLocaleString(lang) })}</span>{" "}
          <Link id={`${base}/ended`} name={t("Look at the memory of {host}", { host: data.ended.name })} to={`/hosts/${encodeURIComponent(data.ended.host)}`} />
        </div>
      )}
      {data.clone_address && canAct && !data.jobs.some((j) => WAITING.includes(j.state) && j.steps.some((step) => step.action === "workload.configure")) && (
        <div className="banner" data-testid="app-clone-address">
          <span>{t("Its clone address is its own guess. SSH answers at {address}.", { address: Object.values(data.clone_address).join(":") })}</span>{" "}
          <Button id={`${base}/clone-address`} name={t("Set this address")} small effect="change" onPress={() => flow.start(() => api.post<Job>(`/api/workloads/${w.id}/settings`, { settings: data.clone_address }))} />
        </div>
      )}
      {sandbox && w.expires_at && <div className="banner">{t("This sandbox has no internet access and is removed automatically at {time}.", { time: new Date(w.expires_at).toLocaleString(lang) })}</div>}

      <Section id={`${base}/where`} name={t("Where it runs")} data-testid="app-where">
        {w.host_id && data.host ? (
          <HostBox label={t("{name} runs at: {places}", { name: w.name, places: data.host.name })}
            host={{ key: "host", name: data.host.name, note: data.host.address, state: w.host_down ? { tone: "bad", word: t("Host is down") } : undefined, to: { id: `${base}/host`, path: `/hosts/${encodeURIComponent(w.host_id)}` } }}
            inside={data.guests.filter((g) => !leftOn(g)).map((g) => ({ key: g.id, name: g.name, note: g.image ?? undefined, state: { tone: guestTone(g.state), word: t(g.state) }, to: { id: `${base}/guests/${g.name}`, path: `/guests/${encodeURIComponent(g.id)}` } }))} />
        ) : <p className="muted">{t("Not deployed yet.")}</p>}
        {/* A host the application left (moved, or gone) may still list its containers. */}
        {[...new Set(data.guests.filter(leftOn).map((g) => g.host_id))].map((old) => {
          const name = hosts?.find((h) => h.id === old)?.name ?? old.replace(/^[a-z]+:/, "");
          return (
            <HostBox key={old} label={t("An old copy of {name} on {host}", { name: w.name, host: name })}
              host={{ key: old, name, note: t("Old copy, not in use"), to: { id: `${base}/old/${name}/host`, path: `/hosts/${encodeURIComponent(old)}` } }}
              inside={data.guests.filter((g) => g.host_id === old && leftOn(g)).map((g) => ({ key: g.id, name: g.name, note: g.image ?? undefined, to: { id: `${base}/old/${name}/${g.name}`, path: `/guests/${encodeURIComponent(g.id)}` } }))} />
          );
        })}
      </Section>

      {canAct && !draft && (
        <fieldset data-testid="app-actions" className="row bare app-actions" disabled={flow.blocked !== null} title={flow.blocked ?? undefined}>
          {w.state === "stopped" ? <Button id={`${base}/actions/start`} name={t("Start")} icon="play" effect="change" disabled={off} onPress={() => act("start")} />
            : <Button id={`${base}/actions/stop`} name={t("Stop")} icon="stop" effect="change" disabled={off} onPress={() => act("stop")} />}
          <Button id={`${base}/actions/restart`} name={t("Restart")} icon="refresh" effect="change" disabled={off} onPress={() => act("restart")} />
          {w.state === "failed" && !data.deploy_blocked && <Button id={`${base}/actions/deploy`} name={t("Deploy again")} icon="refresh" look="primary" effect="change" disabled={off} onPress={() => act("deploy")} />}
          {w.state === "failed" && !data.deploy_blocked && <NewerAdapter id={w.id} base={base} off={off} onUpdate={(adapter) => act("update", { adapter })} />}
          {w.closed_off && <Button id={`${base}/actions/reopen`} name={t("Open again")} icon="shield" look="primary" effect="change" disabled={off} onPress={() => act("reopen")} />}
          <More>
            <Button id={`${base}/actions/test`} name={t("Run checks")} icon="check" small effect="change" disabled={off} onPress={() => act("test")} />
            {!sandbox && running && <Button id={`${base}/actions/move`} name={t("Move to another host")} icon="server" small effect="change" disabled={off} onPress={async (): Promise<ActionResult> => { setMoving(true); return { ok: true, waits: "confirmation" }; }} />}
            {!sandbox && running && <Button id={`${base}/actions/relocate`} name={t("Where it runs")} icon="server" small effect="change" disabled={off} onPress={async (): Promise<ActionResult> => { setRelocating(true); return { ok: true, waits: "confirmation" }; }} />}
            {!sandbox && <Button id={`${base}/actions/sandbox`} name={t("Test a change in a sandbox")} icon="copy" small effect="change" disabled={off} onPress={() => act("sandbox")} />}
            {closable && <Button id={`${base}/actions/close`} name={t("Close off")} icon="shield" small effect="change" disabled={off} onPress={() => act("close")} />}
            <Button id={`${base}/actions/remove`} name={t("Remove")} small look="danger" effect="change" disabled={off} onPress={() => act("remove", { purge: sandbox })} />
            {closable && <p className="small muted">{t("It restarts once, with no port reachable, and keeps its data. The job can be rolled back.")}</p>}
          </More>
        </fieldset>
      )}
      {sick && <Diagnosis id={`${base}/why`} title={t("What is wrong?")} path={`${diagnose}?live=0`} live={w.host_down ? undefined : diagnose} lines={`${diagnose}?lines=1`} host={w.host_id ? `/object/${encodeURIComponent(w.host_id)}` : undefined} />}
      {!sandbox && isAdmin && data.adapter && <GeneratedSecrets workload={w.id} specs={data.adapter.settings} />}
      {!sandbox && canAct && (w.state === "running" || (w.state === "failed" && !data.deploy_blocked)) && data.adapter && <AppSettings key={JSON.stringify(w.settings)} workload={w.id} engine={(data.adapter.provides ?? []).includes("ai-engine")} specs={data.adapter.settings} values={w.settings} onStart={flow.start} services={w.services} chosen={w.memory ?? {}} suggested={data.adapter.services} ownMachine={data.memory_fixed} ports={data.ports} portsFixed={data.ports_fixed} />}
      {canAct && ["running", "testing"].includes(w.state) && data.adapter && <AppCommands actions={(data.adapter.actions ?? []).filter((a) => !inPanel(a))} onAction={act} />}

      <NetworkFlow base={base} workload={w} lines={data.isolation} hostAddress={data.host?.address ?? null} onChange={canAct ? () => { setNet(w.network); setConns(w.connections); setEditNet(true); } : undefined} />
      {!sandbox && running && <AppFirewall workload={w.id} canAct={canAct} start={flow.start} />}
      {!sandbox && <AppPublicEntries workload={w.id} canAct={canAct} start={flow.start} />}
      {!sandbox && <Recovery base={base} workload={w.id} name={w.name} hostName={data.host?.name ?? null} canAct={canAct} onAction={act} />}
      {!sandbox && <EmergencyPath workload={w.id} canAct={canAct} isAdmin={isAdmin} onStart={flow.start} />}
      {!sandbox && <AppVersions workload={w.id} canAct={canAct} onAction={act} />}
      {!sandbox && <Backups workload={w.id} canAct={canAct} onAction={act} />}

      <div className="grid split">
        <Section id={`${base}/checks`} name={t("Checks")} flush>
          <List id={`${base}/checks/list`} name={t("Checks")} items={w.tests} idOf={(x) => `${x.service ?? "app"}-${x.name}`} nameOf={(x) => x.name} empty={t("This application has no checks.")}>
            {(x) => (
              <div className="app-line">
                <div className="row between"><span>{x.name}{x.service && <span className="muted"> · {checkTarget(t, x)}</span>}</span>{x.ok === undefined ? <State tone="plain">–</State> : <State tone={x.ok ? "ok" : "bad"}>{x.ok ? t("passed") : t("failed")}</State>}</div>
                {x.detail && <span className="muted small">{x.detail}</span>}
              </div>
            )}
          </List>
        </Section>
        <Section id={`${base}/resources`} name={t("Resources")}>
          <Facts>
            <Fact id={`${base}/resources/cpu`} name="CPU" value={String(w.resources.cpus)} />
            <Fact id={`${base}/resources/memory`} name={t("Memory")} value={`${w.resources.memory_mb} MB`} />
            <Fact id={`${base}/resources/storage`} name={t("Storage")} value={`${w.resources.storage_gb} GB`} />
            {w.devices.map((d) => <Fact key={`${d.kind}-${d.selector}`} id={`${base}/resources/${d.kind}-${d.selector || "any"}`} name={d.kind.toUpperCase()} value={d.selector || t("any")} />)}
            {Object.keys(w.secrets).length > 0 && <Fact id={`${base}/resources/secrets`} name={t("Secrets")} value={Object.keys(w.secrets).join(", ")} />}
          </Facts>
        </Section>
      </div>
      {consoleTarget && <ConsolePanel target={consoleTarget} label={`${w.name} · ${w.services[0]?.name}`} kind="terminal" />}

      <Section id={`${base}/past`} name={t("Jobs")}>
        {data.jobs.length === 0 ? <p className="muted">–</p> : (
          <Timeline label={t("Jobs of {name}", { name: w.name })} events={data.jobs.map((j) => ({
            key: j.id, name: j.title, when: when(j.updated_at, lang), by: byPerson(j) ? "person" as const : "opstend" as const,
            note: byPerson(j) ? t("by {who}", { who: j.approved_by ?? j.requested_by }) : undefined,
            state: jobWord(j.state), to: { id: `${base}/past/${j.id}`, path: `/jobs/${j.id}` },
          }))} />
        )}
      </Section>

      <Dialog id={`${base}/network`} open={editNet} onClose={() => setEditNet(false)} name={t("Network rules of {name}", { name: w.name })}
        footer={<>
          <Button id={`${base}/network/cancel`} name={t("Cancel")} effect="look" onPress={() => setEditNet(false)} />
          <Button id={`${base}/network/preview`} name={t("Create preview")} look="primary" effect="change" onPress={() => { setEditNet(false); return flow.start(() => api.put<Job>(`/api/workloads/${w.id}/network`, { network: net, connections: conns })); }} />
        </>}>
        {editNet && net && <NetworkEditor id={`${base}/network`} network={net} setNetwork={setNet} connections={conns} setConnections={setConns} self={w.id} />}
      </Dialog>
      {/* Only while open: a closed dialog would keep its "loading" text on the page. */}
      {relocating && <RelocateDialog workload={w.id} name={w.name} open onClose={() => setRelocating(false)} onStart={flow.start} />}
      {moving && <MoveDialog workload={w.id} name={w.name} from={data.host?.name ?? ""} open onClose={() => setMoving(false)} onStart={flow.start} />}
      {confirm.dialog}
      {flow.dialog}
      </>}
    </>
  );
}

/** What comes in, the application, and where it may go: the drawing, and the lines that say it. */
function NetworkFlow({ base, workload: w, lines, hostAddress, onChange }: { base: string; workload: Workload; lines: Line[]; hostAddress: string | null; onChange?: () => void }) {
  const t = useT();
  const { ports, stages, label } = paths(t, w);
  const address = w.address?.split("/")[0] ?? hostAddress;
  const lan = ports.map((p) => w.host_ports?.[`${p.container}/${p.protocol}`] ?? p.container);
  return (
    <Section id={`${base}/flows`} name={t("Isolation and paths")} data-testid="app-flows"
      action={onChange && <Button id={`${base}/flows/change`} name={t("Change")} small effect="look" onPress={onChange} />}>
      <Flow label={label} stages={stages} />
      <Text id={`${base}/flows/lines`} name={t("Isolation and paths")} value={lines.map((l) => `${l.ok ? "✓" : "!"} ${l.text}`).join("\n")}>
        <ul className="checklist">
        {lines.map((l, i) => <li key={i}><span className={l.ok ? "yes" : "attn"}>{l.ok ? "✓" : "!"}</span><span>{l.text}</span></li>)}
      </ul>
      </Text>
      {lan.length > 0 && address && (
        <p className="small row">{t("Open in the local network:")} {lan.map((p) => <Link key={p} id={`${base}/flows/port-${p}`} name={`${address}:${p}`} href={`http://${address}:${p}`} small look="plain" />)}</p>
      )}
    </Section>
  );
}
