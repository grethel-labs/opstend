// A virtual machine or container: its state and what can be done with it first.
import { useState } from "react";
import { api, isProxmox, type Guest, type Host, type Insight, type Job, type Service } from "../../api";
import { ConsolePanel } from "../../components/ConsolePanel";
import { HaCard } from "../../components/HaCard";
import { Loading } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Choice, Dialog, Fact, Facts, Field, Link, List, Meter, Section, State, Table, type ActionResult } from "../../elements";
import { gb, pct, useCan, useData, useLang, useT, useTn, when } from "../../lib";
import { PublishPort } from "../PublicEntry";
import { guestKind, useStates } from "../systems/words";
import { InsightList } from "./insights";
import "../systems/systems.css";

const POWER = [
  { action: "start", icon: "play", when: ["stopped", "paused"], en: "Start" },
  { action: "shutdown", icon: "power", when: ["running"], en: "Shut down" },
  { action: "reboot", icon: "refresh", when: ["running"], en: "Reboot" },
  { action: "suspend", icon: "stop", when: ["running"], en: "Pause" },
  { action: "resume", icon: "play", when: ["paused"], en: "Resume" },
  { action: "stop", icon: "stop", when: ["running", "paused"], en: "Force off" },
];

type Detail = { guest: Guest; host: Host; capabilities: string[]; service: Service | null; jobs: Job[]; insights: Insight[] };
type Ask = "snapshot" | "clone" | "migrate";

export function GuestDetail({ id }: { id: string }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const states = useStates();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const flow = useJobFlow();
  const { data } = useData<Detail>(`/api/guests/${encodeURIComponent(id)}`);
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [dlg, setDlg] = useState<null | Ask>(null);
  const [value, setValue] = useState("");
  if (!data) return <Loading />;
  const { guest: g, host: h, capabilities: caps } = data;
  const job = (action: string, params: Record<string, unknown> = {}): Promise<ActionResult> =>
    flow.start(() => api.post<Job>(`/api/guests/${encodeURIComponent(g.id)}/jobs`, { action, params }));
  const ask = (next: Ask, start: string) => { setValue(start); setDlg(next); };
  const panel = !isAdmin || g.state !== "running" ? null
    : g.kind === "container" && h.platform === "linux" ? <ConsolePanel target={`container:${h.id}:${g.native_id}`} label={g.name} kind="terminal" />
      : caps.includes("console") && g.kind !== "container" ? <ConsolePanel target={g.id} label={g.name} kind="screen" /> : null;
  const state = states.guest(g);
  const power = !g.template && caps.includes("power") ? POWER.filter((p) => p.when.includes(g.state) && !(p.action === "suspend" && g.kind === "lxc")) : [];
  const targets = (hosts ?? []).filter((x) => (g.hypervisor ? isProxmox(x) : x.platform === h.platform) && x.id !== h.id);
  const title = dlg === "snapshot" ? t("Create snapshot") : dlg === "clone" ? t("Create a new VM or container") : t("Move to another host");
  const create = async (): Promise<ActionResult> => {
    const d = dlg;
    setDlg(null);
    if (d === "snapshot") return job("snapshot", { name: value });
    if (d === "clone") return job("clone", { name: value });
    return job("migrate", { host: value });
  };

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="guest/list" name={t("VMs and containers")} to="/infra?tab=guests" /> · <Link id="guest/host" name={h.name} to={`/hosts/${encodeURIComponent(h.id)}`} /></div>
          <h1>{g.name}</h1>
          <p className="muted">{guestKind(g)} · {g.image ?? `#${g.native_id}`} {g.uptime_s ? `· ${tn("up for {count} day", "up for {count} days", Math.round(g.uptime_s / 86400))}` : ""}</p>
        </div>
        <State tone={state.tone}>{state.word}</State>
      </div>

      {canAct && (
        <div className="row detail-actions" data-together="">
          {power.map((p) => (
            <Button key={p.action} id={`guest/power/${p.action}`} name={t(p.en)} icon={p.icon} look={p.action === "stop" ? "danger" : "plain"}
              effect="change" onPress={() => job("power", { action: p.action })} />
          ))}
          {caps.includes("snapshot") && <Button id="guest/snapshot" name="Snapshot" icon="camera" effect="look" onPress={() => ask("snapshot", `before-${new Date().toISOString().slice(0, 10)}`)} />}
          {caps.includes("backup") && <Button id="guest/backup" name={t("Back up")} icon="download" effect="change" onPress={() => job("backup", { destination: "local" })} />}
          {caps.includes("clone") && <Button id="guest/clone" name={g.template ? t("New from template") : t("Clone")} icon="copy" effect="look" onPress={() => ask("clone", `${g.name}-copy`)} />}
          {caps.includes("migrate") && <Button id="guest/migrate" name={t("Move")} icon="move" effect="look" onPress={() => ask("migrate", "")} />}
          {!g.template && g.kind !== "container" && <PublishPort preset={{ kind: "guest", id: g.id }} />}
        </div>
      )}

      <InsightList items={data.insights} />
      <div className={panel ? "halves" : "grid"}>
        <Section id="guest/load" name={t("Load")}>
          <Facts>
            <Fact id="guest/load/cpu" name="CPU" value={pct(g.usage.cpu_pct)}>
              {pct(g.usage.cpu_pct)} · {g.capacity.cpu_cores} vCPU<Meter id="guest/load/cpu/meter" name={`CPU ${g.name}`} value={g.usage.cpu_pct} max={100} />
            </Fact>
            <Fact id="guest/load/memory" name={t("Memory")} value={`${gb(g.usage.memory_mb)} / ${gb(g.capacity.memory_mb)}`}>
              {gb(g.usage.memory_mb)} / {gb(g.capacity.memory_mb)}<Meter id="guest/load/memory/meter" name={`${t("Memory")} ${g.name}`} value={g.usage.memory_mb} max={g.capacity.memory_mb} />
            </Fact>
          </Facts>
        </Section>
        {panel}
      </div>
      <div className="grid split">
        <div className="grid">
          <Section id="guest/snapshots" name={t("Snapshots")} flush>
            <List id="guest/snapshots/list" name={t("Snapshots")} items={g.snapshots} idOf={(s) => s.name} nameOf={(s) => s.name} empty={t("No snapshots.")}>
              {(s) => (
                <div className="item">
                  <div className="row between">
                    <b>{s.name}</b>
                    {canAct && <div className="row">
                      <Button id={`guest/snapshots/list/${s.name}/back`} name={t("Roll back")} small effect="change" onPress={() => job("snapshot_rollback", { name: s.name })} />
                      <Button id={`guest/snapshots/list/${s.name}/delete`} name={t("Delete")} small look="danger" effect="change" onPress={() => job("snapshot_delete", { name: s.name })} />
                    </div>}
                  </div>
                  {s.created_at && <span className="muted small">{when(s.created_at, lang)}</span>}
                </div>
              )}
            </List>
          </Section>
          {(h.platform === "proxmox" || !!g.hypervisor) && !g.template && <HaCard guestId={g.id} />}
        </div>
        <div className="grid">
          {data.service && (
            <Section id="guest/service" name={t("Service")}>
              <div className="stack"><div className="row between"><b>{data.service.name}</b><Pill state={data.service.health} /></div>
                <span className="muted small">{data.service.description}</span>
                {data.service.endpoints.map((e) => <span key={e} className="mono small">{e}</span>)}</div>
            </Section>
          )}
          <Section id="guest/jobs" name={t("Jobs")} flush>
            <List id="guest/jobs/list" name={t("Jobs")} items={data.jobs} idOf={(j) => j.id} nameOf={(j) => j.title} empty={t("None yet.")}>
              {(j) => (
                <div className="item">
                  <div className="row between"><Link id={`guest/jobs/list/${j.id}/open`} name={j.title} to={`/jobs/${j.id}`} /><Pill state={j.state} /></div>
                  <span className="muted small">{when(j.updated_at, lang)}</span>
                </div>
              )}
            </List>
          </Section>
        </div>
      </div>
      <Section id="guest/network" name={t("Network")} flush>
        <Table id="guest/network/nics" name={t("Network")} items={g.nics} idOf={(n) => n.name} nameOf={(n) => n.name} empty="–" columns={[
          { key: "nic", name: "NIC", cell: (n) => n.name },
          { key: "mac", name: "MAC", cell: (n) => <span className="mono">{n.mac ?? "–"}</span> },
          { key: "bridge", name: "Bridge", cell: (n) => n.bridge ?? "–" },
          { key: "vlan", name: "VLAN", numbers: true, cell: (n) => n.vlan ?? "–" },
          { key: "address", name: t("Address"), cell: (n) => <span className="mono">{n.ips.join(", ") || "DHCP"}</span> },
        ]} />
      </Section>

      <Dialog id="guest/dialog" open={dlg !== null} onClose={() => setDlg(null)} name={title}
        footer={<>
          <Button id="guest/dialog/cancel" name={t("Cancel")} effect="look" onPress={() => setDlg(null)} />
          <Button id="guest/dialog/create" name={t("Create preview")} look="primary" effect="change" disabled={!value && t("Choose or name something first.")} onPress={create} />
        </>}>
        {dlg === "migrate" ? (
          <Choice id="guest/dialog/host" name={t("Target host")} value={value} onChange={setValue} help={t("Only hosts of the same platform. VMs move live, containers restart briefly.")}
            options={[{ value: "", name: "–" }, ...targets.map((x) => ({ value: x.id, name: x.name }))]} />
        ) : (
          <Field id="guest/dialog/name" name={t("Name")} value={value} share="value" onChange={(v) => setValue(v.replace(/[^a-zA-Z0-9._-]/g, "-"))} />
        )}
      </Dialog>
      {flow.dialog}
    </>
  );
}
