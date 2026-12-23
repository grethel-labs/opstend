import { useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading } from "../components/ui";
import { href, useCan, useData, useT, useTn } from "../lib";
import { FirewallWaits } from "../components/FirewallWaiting";
import { ProxmoxFirewall } from "../components/ProxmoxFirewall";
import { TaskSteps, useTask, type Task } from "./AddHost";

type Cluster = {
  id: string; name: string; cluster: string; corosync: string | null; quorate: boolean | null; votes: number; guests?: number; error?: string;
  nodes?: { name: string; online: boolean }[]; resources?: { sid: string; requested: string; state: string | null; node: string | null }[]; manager?: string | null;
};
type Check = { ok: boolean; text: string; blocking: boolean };

export function ProxmoxClusters() {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Cluster[]>("/api/proxmox", ["tick", "onboarding", "job"]);
  const [joining, setJoining] = useState(false);
  // The same element (`key`) while the page loads and after: a press is not lost in between.
  const waits = <FirewallWaits key="waits" />;
  if (!data) return <>{waits}<Loading /></>;
  const standalone = data.filter((c) => !c.corosync && !c.error);

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/infra")}>{t("Hosts")}</a></div>
          <h1>{t("Proxmox clusters")}</h1>
          <p className="muted">{t("One or more Proxmox nodes joined into one HA host.")}</p>
        </div>
        {isAdmin && standalone.length >= 2 && !joining && (
          <button className="btn primary" onClick={() => setJoining(true)} data-zorec="pve-join"><Icon name="cluster" size={16} />{t("Join into an HA cluster")}</button>
        )}
      </div>
      {waits}
      {joining && <JoinWizard nodes={standalone} onClose={() => { setJoining(false); reload(); }} />}
      {data.length === 0 && <Card><Empty>{t("Add Proxmox nodes with the + button first.")}</Empty></Card>}
      <div className="grid cols-2">
        {data.map((c) => (
          <Card key={c.id} title={c.corosync ? t("Cluster {name}", { name: c.corosync }) : c.name} sub={c.corosync ? `${tn("{n} vote", "{n} votes", c.votes, { n: c.votes })}${c.guests !== undefined ? ` · ${tn("{guests} VM or container", "{guests} VMs and containers", c.guests, { guests: c.guests })}` : ""}` : t("Standalone node")}
            action={c.corosync && (c.votes >= 3 ? <span className="pill ok">{t("HA ready")}</span> : <span className="pill warn">{t("HA needs 3 votes")}</span>)}>
            {c.error && <div className="banner warn small">{c.error}</div>}
            <div className="chips">
              {c.nodes?.map((n) => <span key={n.name} className={`pill ${n.online ? "ok" : "bad"}`}>{n.name}</span>)}
              {c.corosync && (c.quorate ? <span className="pill plain">{t("quorate")}</span> : <span className="pill bad">{t("no quorum")}</span>)}
            </div>
            {c.corosync && (
              <div style={{ marginTop: 12 }}>
                <b className="small">{t("Highly available VMs and containers")}</b>
                {c.manager && <div className="small muted">{t("HA manager: {name}", { name: c.manager })}</div>}
                {!c.resources?.length && <p className="small muted">{t("No VM or container is highly available yet. Turn it on from its page.")}</p>}
                {c.resources?.map((r) => (
                  <div key={r.sid} className="row between small"><span className="mono">{r.sid} · {r.node ?? "–"}</span><span className={`pill ${r.state === "started" ? "ok" : r.state === "error" || r.state === "fence" ? "bad" : "warn"}`}>{r.state ?? r.requested}</span></div>
                ))}
              </div>
            )}
          </Card>
        ))}
      </div>
      {data.filter((c) => !c.error).map((c) => <ProxmoxFirewall key={c.id} cluster={c.cluster} />)}
    </>
  );
}

function JoinWizard({ nodes, onClose }: { nodes: Cluster[]; onClose: () => void }) {
  const t = useT();
  const [chosen, setChosen] = useState<string[]>(nodes.map((n) => n.id));
  const [founder, setFounder] = useState(nodes[0]?.id ?? "");
  const [name, setName] = useState("homelab");
  const [passwords, setPasswords] = useState<Record<string, string>>({});
  const [checks, setChecks] = useState<{ ok: boolean; checks: Check[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const task = useTask(taskId);
  const members = chosen.filter((c) => c !== founder);
  const ready = chosen.includes(founder) && members.length >= 1 && chosen.every((c) => passwords[c]) && /^[A-Za-z][A-Za-z0-9-]{0,14}$/.test(name);
  const body = () => ({ name, founder, members, passwords: Object.fromEntries(chosen.map((c) => [c, passwords[c]])) });

  async function run(path: string) {
    setBusy(true);
    setError(null);
    try {
      if (path.endsWith("preflight")) setChecks(await api.post<{ ok: boolean; checks: Check[] }>(path, body()));
      else {
        const r = await api.post<Task>(path, body());
        setPasswords({});
        setTaskId(r.id);
      }
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={t("Join into an HA cluster")} sub={t("Choose at least two single nodes. The first one keeps its VMs and containers; the others must be empty.")} action={<button className="btn small ghost" onClick={onClose}>{t("Close")}</button>}>
      {taskId ? (
        <>
          {task ? <TaskSteps task={task} /> : <Loading />}
          {task && task.state !== "running" && <div className="row" style={{ marginTop: 12 }}><button className="btn primary" onClick={onClose}>{t("Done")}</button></div>}
        </>
      ) : (
        <div className="stack">
          <div className="row" style={{ alignItems: "flex-end" }}>
            <label className="lbl">{t("Cluster name")}<input className="field" name="cluster-name" value={name} onChange={(e) => { setName(e.target.value); setChecks(null); }} maxLength={15} /></label>
            <label className="lbl">{t("First node (keeps its VMs and containers)")}
              <select className="field" name="founder" value={founder} onChange={(e) => { setFounder(e.target.value); setChecks(null); }}>
                {nodes.filter((n) => chosen.includes(n.id)).map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
              </select>
            </label>
          </div>
          <div className="stack">
            {nodes.map((n) => (
              <div key={n.id} className="join-row">
                <label className="chk"><input type="checkbox" checked={chosen.includes(n.id)} onChange={(e) => { setChosen(e.target.checked ? [...chosen, n.id] : chosen.filter((c) => c !== n.id)); setChecks(null); }} />{n.name}</label>
                {chosen.includes(n.id) && <input className="field" type="password" autoComplete="new-password" name={`password-${n.id}`} aria-label={t("Root password of {node}", { node: n.name })} placeholder={t("Root password of {node}", { node: n.name })} value={passwords[n.id] ?? ""} onChange={(e) => { setPasswords({ ...passwords, [n.id]: e.target.value }); setChecks(null); }} />}
              </div>
            ))}
          </div>
          {checks && (
            <ul className="checks single" data-testid="preflight">
              {checks.checks.map((c, i) => <li key={i}><span className={c.ok ? "ok-text" : "warn-text"}>{c.ok ? "✓" : c.blocking ? "✗" : "!"}</span>{c.text}</li>)}
            </ul>
          )}
          {error && <div className="banner warn">{error}</div>}
          {checks?.ok && <div className="banner warn small">{t("This cannot be undone with one click: the nodes' certificates and settings change.")}</div>}
          <div className="row">
            <button className="btn" disabled={!ready || busy} onClick={() => run("/api/proxmox/preflight")}>{busy ? <span className="spinner" /> : <Icon name="check" size={14} />}{t("Check")}</button>
            <button className="btn primary" disabled={!ready || !checks?.ok || busy} onClick={() => run("/api/proxmox/cluster")} data-zorec="pve-create"><Icon name="cluster" size={14} />{t("Create the cluster")}</button>
          </div>
        </div>
      )}
    </Card>
  );
}
