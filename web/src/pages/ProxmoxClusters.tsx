// Proxmox systems: each is a box with its nodes, then what is highly available on it and its
// firewall. What waits for a person stands on top.
import { useState } from "react";
import { api } from "../api";
import { FirewallWaits } from "../components/FirewallWaiting";
import { ProxmoxFirewall } from "../components/ProxmoxFirewall";
import { Loading } from "../components/ui";
import { Button, Choice, Field, Link, List, Section, State, Switch, Table, Text, type ActionResult, type Tone } from "../elements";
import { useCan, useData, useT, useTn } from "../lib";
import { HostBox } from "../look/drawings";
import { TaskSteps, useTask, type Task } from "./AddHost";
import "./systems/systems.css";

type Resource = { sid: string; requested: string; state: string | null; node: string | null };
type Cluster = {
  id: string; name: string; cluster: string; corosync: string | null; quorate: boolean | null; votes: number; guests?: number; error?: string;
  nodes?: { name: string; online: boolean }[]; resources?: Resource[]; manager?: string | null;
};
type Check = { ok: boolean; text: string; blocking: boolean };
type Preflight = { ok: boolean; checks: Check[] };

const resourceTone = (state: string | null): Tone => (state === "started" ? "ok" : state === "error" || state === "fence" ? "bad" : "warn");

export function ProxmoxClusters() {
  const t = useT();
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
          <div className="eyebrow"><Link id="pve/hosts" name={t("Hosts")} to="/infra" /></div>
          <h1>{t("Proxmox clusters")}</h1>
          <p className="muted">{t("One or more Proxmox nodes joined into one HA host.")}</p>
        </div>
        {isAdmin && standalone.length >= 2 && !joining && (
          <Button id="pve/join" name={t("Join into an HA cluster")} look="primary" icon="cluster" effect="look" data-zorec="pve-join" onPress={() => setJoining(true)} />
        )}
      </div>
      {waits}
      {joining && <JoinWizard nodes={standalone} onClose={() => { setJoining(false); reload(); }} />}
      {data.length === 0 && <Text id="pve/none" name={t("Proxmox clusters")} quiet>{t("Add Proxmox nodes with the + button first.")}</Text>}
      {data.map((c) => (
        <div key={c.id} className="stack">
          <Machine system={c} />
          {!c.error && <ProxmoxFirewall cluster={c.cluster} name={c.corosync ?? c.name} />}
        </div>
      ))}
    </>
  );
}

function Machine({ system: c }: { system: Cluster }) {
  const t = useT();
  const tn = useTn();
  const id = `pve-system-${c.id}`;
  const title = c.corosync ? t("Cluster {name}", { name: c.corosync }) : c.name;
  const ready = c.votes >= 3 ? t("HA ready") : t("HA needs 3 votes");
  const note = !c.corosync ? t("Standalone node") : [
    tn("{n} vote", "{n} votes", c.votes, { n: c.votes }),
    c.guests !== undefined && tn("{guests} VM or container", "{guests} VMs and containers", c.guests, { guests: c.guests }),
    // without a quorum the box says that, and how far high availability is stands here
    c.quorate ? t("quorate") : ready,
    c.manager && t("HA manager: {name}", { name: c.manager }),
  ].filter(Boolean).join(" · ");
  const state: { tone: Tone; word: string } | undefined = !c.corosync ? undefined
    : !c.quorate ? { tone: "bad", word: t("no quorum") }
    : { tone: c.votes >= 3 ? "ok" : "warn", word: ready };
  const nodes = (c.nodes ?? []).map((n) => ({ key: n.name, name: n.name, state: n.online ? { tone: "ok" as const, word: t("online") } : { tone: "bad" as const, word: t("offline") } }));
  const said = [title, note, state?.word, ...nodes.map((n) => `${n.name} ${n.state.word}`)].filter(Boolean).join(" · ");
  return (
    <>
      <Text id={id} name={title} value={said}>
        <HostBox label={said} host={{ key: c.id, name: title, note, state }} inside={nodes} />
      </Text>
      {c.error && <Text id={`${id}/problem`} name={t("That did not work")} value={c.error}><p className="field-why bad">{c.error}</p></Text>}
      {c.corosync && (
        <Section id={`${id}/ha`} name={t("Highly available VMs and containers")} flush>
          <Table<Resource> id={`${id}/ha/list`} name={t("Highly available VMs and containers")} items={c.resources ?? []} idOf={(r) => r.sid.replace(":", "-")} nameOf={(r) => r.sid}
            empty={t("No VM or container is highly available yet. Turn it on from its page.")}
            columns={[
              { key: "sid", name: "ID", cell: (r) => <span className="mono">{r.sid}</span> },
              { key: "node", name: t("Node"), cell: (r) => r.node ?? "–" },
              { key: "state", name: t("State"), cell: (r) => <State tone={resourceTone(r.state)}>{r.state ?? r.requested}</State> },
            ]} />
        </Section>
      )}
    </>
  );
}

function JoinWizard({ nodes, onClose }: { nodes: Cluster[]; onClose: () => void }) {
  const t = useT();
  const [chosen, setChosen] = useState<string[]>(nodes.map((n) => n.id));
  const [founder, setFounder] = useState(nodes[0]?.id ?? "");
  const [name, setName] = useState("homelab");
  const [passwords, setPasswords] = useState<Record<string, string>>({});
  const [checks, setChecks] = useState<Preflight | null>(null);
  const [busy, setBusy] = useState<"check" | "create" | null>(null);
  const [error, setError] = useState("");
  const [taskId, setTaskId] = useState<string | null>(null);
  const task = useTask(taskId);
  const members = chosen.filter((c) => c !== founder);
  const ready = chosen.includes(founder) && members.length >= 1 && chosen.every((c) => passwords[c]) && /^[A-Za-z][A-Za-z0-9-]{0,14}$/.test(name);
  const notReady = !ready && t("Choose at least two nodes and give their passwords and a cluster name.");
  const body = () => ({ name, founder, members, passwords: Object.fromEntries(chosen.map((c) => [c, passwords[c]])) });
  const changed = <V,>(set: (value: V) => void) => (value: V) => { set(value); setChecks(null); setError(""); };

  async function send(what: "check" | "create", call: () => Promise<void>): Promise<ActionResult> {
    setBusy(what);
    setError("");
    try {
      await call();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(null);
    }
  }
  const check = () => send("check", async () => setChecks(await api.post<Preflight>("/api/proxmox/preflight", body())));
  const create = () => send("create", async () => {
    const task = await api.post<Task>("/api/proxmox/cluster", body());
    setPasswords({});
    setTaskId(task.id);
  });

  return (
    <Section id="pve-join" name={t("Join into an HA cluster")} sub={t("Choose at least two single nodes. The first one keeps its VMs and containers; the others must be empty.")}
      action={<Button id="pve-join/close" name={t("Close")} small look="quiet" effect="look" onPress={onClose} />}>
      {taskId ? (
        <div className="stack">
          {task ? <TaskSteps task={task} /> : <Loading />}
          {task && task.state !== "running" && <div className="row"><Button id="pve-join/done" name={t("Done")} look="primary" effect="look" onPress={onClose} /></div>}
        </div>
      ) : (
        <div className="stack">
          <div className="row" style={{ alignItems: "flex-end" }}>
            <Field id="pve-join/name" name={t("Cluster name")} field="cluster-name" share="value" value={name} onChange={changed(setName)} maxLength={15} />
            <Choice id="pve-join/founder" name={t("First node (keeps its VMs and containers)")} field="founder" value={founder} onChange={changed(setFounder)}
              options={nodes.filter((n) => chosen.includes(n.id)).map((n) => ({ value: n.id, name: n.name }))} />
          </div>
          {nodes.map((n) => (
            <div key={n.id} className="join-row">
              <Switch id={`pve-join/node-${n.id}`} name={n.name} on={chosen.includes(n.id)} onChange={changed((on: boolean) => setChosen((c) => (on ? [...c, n.id] : c.filter((x) => x !== n.id))))} />
              {chosen.includes(n.id) && (
                <Field id={`pve-join/password-${n.id}`} name={t("Root password of {node}", { node: n.name })} field={`password-${n.id}`} type="password" autoComplete="new-password"
                  value={passwords[n.id] ?? ""} onChange={changed((text: string) => setPasswords((p) => ({ ...p, [n.id]: text })))} />
              )}
            </div>
          ))}
          {checks && (
            <List id="pve-join/checks" name={t("Checks")} items={checks.checks.map((c, i) => ({ ...c, i }))} idOf={(c) => String(c.i)} nameOf={(c) => c.text} data-testid="preflight">
              {(c) => <><State tone={c.ok ? "ok" : c.blocking ? "bad" : "warn"}>{c.ok ? "✓" : c.blocking ? "✗" : "!"}</State><span>{c.text}</span></>}
            </List>
          )}
          {error && <div role="alert"><Text id="pve-join/problem" name={t("That did not work")} value={error}><p className="field-why bad">{error}</p></Text></div>}
          {checks?.ok && (
            <Text id="pve-join/warning" name={t("Before you create it")}>
              <p className="field-why">{t("This cannot be undone with one click: the nodes' certificates and settings change.")}</p>
            </Text>
          )}
          <div className="row">
            <Button id="pve-join/check" name={t("Check")} icon="check" effect="change" by="person" call="POST /api/proxmox/preflight" busy={busy === "check"} disabled={notReady || (busy === "create" && t("Loading …"))} onPress={check} />
            <Button id="pve-join/create" name={t("Create the cluster")} look="primary" icon="cluster" effect="change" by="person" call="POST /api/proxmox/cluster" data-zorec="pve-create"
              busy={busy === "create"} disabled={notReady || (!checks?.ok && t("Check the nodes first.")) || (busy === "check" && t("Loading …"))} onPress={create} />
          </div>
        </div>
      )}
    </Section>
  );
}
