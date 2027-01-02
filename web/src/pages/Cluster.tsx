import { useState } from "react";
import { api, type Job } from "../api";
import { ConnectNode } from "../components/ConnectNode";
import { NodeWay } from "../components/NodeWay";
import { Loading } from "../components/Loading";
import { Pill } from "../components/Pill";
import { useJobFlow } from "../components/jobFlow";
import { BigFact, Button, Dialog, Field, List, Section, Switch, Table, type ActionResult, type Column, type Tone } from "../elements";
import { gb, go, useCan, useData, useLang, useRoute, useT, when } from "../lib";
import { HostBox } from "../look/drawings";
import "./systems/systems.css";

type Node = { id: string; name: string; address: string; version: string; state: string; voter: boolean; half_vote?: boolean; site: string; labels: Record<string, string>; last_seen: string; capacity: { cpu_cores: number; memory_mb: number }; usage: { cpu_pct: number | null; memory_mb: number | null } };
/** The installer of the release the cluster runs, not of the newest one. */
const install = (version: string) => `curl -fsSL https://github.com/grethel-labs/opstend/releases/download/v${version}/install.sh | $(command -v sudo || echo env) sh -s -- --version ${version}`;
/** Healthy last: what needs a look stands first. */
const RANK: Record<string, number> = { down: 0, suspect: 1, joining: 2, draining: 2, healthy: 3 };
const TONE: Record<string, Tone> = { down: "bad", suspect: "warn", joining: "info", draining: "info", healthy: "ok" };

type Data = {
  raft: { id: string; role: string; term: number; leader: string | null; voters: string[]; weak?: string | null; commit_index: number };
  nodes: Node[];
  if_fails?: { node: string; text: string }[];
  placement: { assignments?: Record<string, string[]>; reasons?: Record<string, string>; unplaced?: Record<string, string> };
  roles: { name: string; description: string }[];
  candidates: { address: string; kind: string; name: string | null; detail: Record<string, string> }[];
};

export function Cluster() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Data>("/api/cluster");
  const route = useRoute();
  const flow = useJobFlow();
  const operation = route.params.get("operation");
  const target = isAdmin ? data?.nodes.find((n) => n.id === route.params.get("node")) : undefined;
  const close = () => go("/cluster");
  const [choosing, setChoosing] = useState<Node | null>(null);
  if (!data) return <Loading />;
  const names = Object.fromEntries(data.nodes.map((n) => [n.id, n.name]));
  const a = data.placement.assignments ?? {};
  const nodes = [...data.nodes].sort((x, y) => (RANK[x.state] ?? 0) - (RANK[y.state] ?? 0) || x.name.localeCompare(y.name));
  const rolesOf = (n: Node) => Object.entries(a).filter(([, ids]) => ids.includes(n.id)).map(([r]) => r);
  const words: Record<string, string> = { healthy: t("Healthy"), suspect: t("Suspect"), down: t("Down"), joining: t("Joining"), draining: t("Draining") };
  const voter = (n: Node) => data.raft.weak === n.id ? t("Half vote") : t("Voter");
  const majority = data.raft.weak
    ? t("{name} has half a vote, so there is never a tie", { name: names[data.raft.weak] ?? data.raft.weak })
    : t("Majority: {v_2_1}", { v_2_1: Math.floor(data.raft.voters.length / 2) + 1 });
  const columns: Column<Node>[] = [
    { key: "node", name: t("Node"), cell: (n) => <><b>{n.name}</b>{n.voter && <span className="pill info plain cluster-voter">{voter(n)}</span>}<span className="sub">{n.address} · {n.site}</span></> },
    { key: "roles", name: t("Roles"), cell: (n) => <span className="small">{rolesOf(n).join(", ") || "–"}</span> },
    { key: "arch", name: t("Architecture"), cell: (n) => n.labels.arch ?? "–" },
    { key: "resources", name: t("Resources"), numbers: true, cell: (n) => <span className="small">{n.capacity.cpu_cores} CPU · {gb(n.capacity.memory_mb)}</span> },
    { key: "version", name: "Version", numbers: true, cell: (n) => n.version },
    { key: "state", name: t("State"), cell: (n) => <><Pill state={n.state} /><span className="sub">{when(n.last_seen, lang)}</span></> },
    { key: "decide", name: t("May decide"), cell: (n) => {
      if (managed(n)) return <span className="muted small">{t("No, only managed")}</span>;
      const answer = n.labels.voter === "no" ? t("No") : t("Yes");
      if (!isAdmin) return <span className="small">{answer}</span>;
      return (
        <Button id={`cluster/nodes/${n.id}/decide`} name={t("May {name} be a controller?", { name: n.name })} small effect="draft" onPress={() => setChoosing(n)}>
          <span className="sr-only">{t("May {name} be a controller?", { name: n.name })} </span>{answer}
        </Button>
      );
    } },
    ...(isAdmin ? [{ key: "actions", name: t("Actions"), cell: (n: Node) => (
      <div className="row cluster-actions">
        <Button id={`cluster/nodes/${n.id}/edit`} name={t("Edit")} small look="quiet" effect="look" onPress={() => go(`/cluster?operation=edit&node=${encodeURIComponent(n.id)}`)} />
        <Button id={`cluster/nodes/${n.id}/remove`} name={t("Remove")} small look="quiet" effect="look" onPress={() => go(`/cluster?operation=remove&node=${encodeURIComponent(n.id)}`)} />
      </div>
    ) }] : []),
  ];
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Cluster and roles")}</h1>
          <p className="muted">{t("Not every node runs everything. OpsTend spreads roles by capacity, site and labels. If a node fails, the remaining voters elect a new leader within seconds and move its roles.")}</p>
        </div>
        {isAdmin && <ConnectNode />}
      </div>
      <div className="grid cols-4">
        <BigFact id="cluster/leader" name={t("Leader")} value={names[data.raft.leader ?? ""] ?? data.raft.leader ?? "–"} hint={`Term ${data.raft.term}`} />
        <BigFact id="cluster/voters" name={t("Voter")} value={String(data.raft.voters.length)} hint={majority} />
        <BigFact id="cluster/count" name={t("Nodes")} value={String(data.nodes.length)} hint={`${data.nodes.filter((n) => n.state === "healthy").length} ${t("healthy")}`} />
        <BigFact id="cluster/discovered" name={t("Discovered")} value={String(data.candidates.length)} hint={t("waiting to join")} />
      </div>
      <div className="cluster-boxes">
        {nodes.map((n) => (
          <HostBox key={n.id}
            label={t("{name}: {state}. Roles: {count}", { name: n.name, state: words[n.state] ?? n.state, count: rolesOf(n).length })}
            host={{ key: n.id, name: n.name, note: [n.address, n.site, n.voter ? voter(n) : ""].filter(Boolean).join(" · "), state: { tone: TONE[n.state] ?? "plain", word: words[n.state] ?? n.state }, to: { id: `cluster/boxes/${n.id}`, path: `/cluster?el=${encodeURIComponent(`cluster/nodes/${n.id}`)}` } }}
            inside={rolesOf(n).map((r) => ({ key: r, name: r }))} />
        ))}
      </div>
      {isAdmin && nodes.map((n) => <NodeWay key={n.id} node={n.id} start={flow.start} />)}
      <Section id="cluster/table" name={t("Nodes")} flush>
        <Table id="cluster/nodes" name={t("Nodes")} items={nodes} idOf={(n) => n.id} nameOf={(n) => n.name} columns={columns} />
      </Section>
      {data.if_fails && data.if_fails.length > 1 && (
        <Section id="cluster/if-fails" name={t("If a node fails")} flush>
          <List id="cluster/if-fails/list" name={t("If a node fails")} items={data.if_fails} idOf={(o) => o.node} nameOf={(o) => o.text}>
            {(o) => <span className="item small" data-testid="if-fails">{o.text}</span>}
          </List>
          {data.raft.voters.length > 1 && <div className="item muted small">{t("To confirm that a node may continue without the others, stop OpsTend on it and run sudo opstend recovery quorum there. Do this only when the others are gone for good.")}</div>}
        </Section>
      )}
      {isAdmin && route.params.has("node") && !target && <div className="banner warn" role="alert">{t("Unknown node")}</div>}
      {target && operation === "edit" && <EditNode key={route.params.toString()} node={target}
        name={route.params.get("name")} controller={route.params.get("controller")} onClose={close}
        onPreview={(fields) => { close(); return flow.start(() => api.post<Job>("/api/cluster/host-changes", { operation: "edit", target: target.id, ...fields })); }} />}
      {target && operation === "remove" && <RemoveNode node={target} onClose={close}
        onPreview={() => { close(); return flow.start(() => api.post<Job>(`/api/cluster/nodes/${encodeURIComponent(target.id)}/remove`, {})); }} />}
      {flow.dialog}
      {choosing && <ChooseController node={choosing} onClose={() => setChoosing(null)} onDone={() => { setChoosing(null); reload(); }} />}
      <Section id="cluster/roles" name={t("Role placement")} flush>
        <List id="cluster/roles/list" name={t("Role placement")} items={data.roles} idOf={(r) => r.name} nameOf={(r) => r.name}>
          {(r) => (
            <div className="item cluster-role">
              <div className="row between"><b>{r.name}</b><span className="small">{(a[r.name] ?? []).map((id) => names[id] ?? id).join(", ") || <span className="pill bad plain">{t("not placed")}</span>}</span></div>
              <span className="muted small">{t(r.description)} · {data.placement.reasons?.[r.name] ?? ""}</span>
            </div>
          )}
        </List>
      </Section>
      <Section id="cluster/new" name={t("New nodes and systems")} sub={t("Found through beacons and scans of private networks")} flush>
        {data.candidates.length === 0 ? (
          <div className="item">
            <span className="muted">{t("No new systems found. New nodes appear here as soon as the OpsTend agent runs there.")}</span>
            <div className="mono small">{install((data.nodes.find((n) => n.id === data.raft.leader) ?? data.nodes[0]).version)}</div>
          </div>
        ) : (
          <List id="cluster/new/list" name={t("New nodes and systems")} items={data.candidates} idOf={(c) => `${c.address}-${c.kind}`} nameOf={(c) => c.name ?? c.address}>
            {(c) => <div className="item"><b>{c.name ?? c.address}</b><span className="muted small">{c.kind} · {c.address}</span></div>}
          </List>
        )}
      </Section>
    </>
  );
}

const managed = (n: Node) => (n.labels.trust ?? (n.labels.external === "yes" ? "managed" : "member")) === "managed";

/** Allow or exclude a node as a controller; says what follows before anything changes. */
function ChooseController({ node, onClose, onDone }: { node: Node; onClose: () => void; onDone: () => void }) {
  const t = useT();
  const may = node.labels.voter === "no";
  const { data, error } = useData<{ blockers: string[]; warnings: string[] }>(`/api/cluster/nodes/${encodeURIComponent(node.id)}/controller?may=${may}`, []);
  const [failed, setFailed] = useState<string | null>(null);
  const apply = async (): Promise<ActionResult> => {
    try {
      await api.put(`/api/cluster/nodes/${encodeURIComponent(node.id)}/controller`, { may });
      onDone();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setFailed(reason);
      return { ok: false, reason };
    }
  };
  const title = may ? t("Let {name} be a controller", { name: node.name }) : t("Never let {name} be a controller", { name: node.name });
  return (
    <Dialog id="cluster/controller" name={title} open onClose={onClose}
      footer={<>
        <Button id="cluster/controller/cancel" name={t("Cancel")} effect="look" onPress={onClose} />
        <Button id="cluster/controller/apply" name={t("Apply")} look="primary" effect="change" call="PUT /api/cluster/nodes/{}/controller"
          disabled={(!data || data.blockers.length > 0) && t("It cannot be changed right now.")} onPress={apply} />
      </>}>
      <div className="stack">
        {(error || failed) && <div className="banner warn small" role="alert">{error || failed}</div>}
        {!data && !error && <Loading />}
        {data?.blockers.map((b) => <div key={b} className="banner warn small">{b}</div>)}
        <p className="small">{may
          ? t("OpsTend may then give it a vote. A controller holds the cluster's data and the key to its secrets.")
          : t("It loses its vote, if it has one. It stays a full member and keeps the cluster's data.")}</p>
        {data?.warnings.map((w) => <div key={w} className="banner warn small">{w}</div>)}
      </div>
    </Dialog>
  );
}

type NodeEdit = { name?: string; controller?: boolean };

function EditNode({ node, name: wantedName, controller, onClose, onPreview }: {
  node: Node; name: string | null; controller: string | null; onClose: () => void; onPreview: (edit: NodeEdit) => Promise<ActionResult>;
}) {
  const t = useT();
  const permitted = node.labels.voter !== "no";
  const [name, setName] = useState(wantedName ?? node.name);
  const [may, setMay] = useState(controller === "true" || (controller !== "false" && permitted));
  const fields: NodeEdit = {};
  if (name.trim() !== node.name) fields.name = name.trim();
  if (!managed(node) && may !== permitted) fields.controller = may;
  const valid = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(name.trim());
  return (
    <Dialog id="cluster/edit" name={t("Edit {name}", { name: node.name })} open onClose={onClose}
      footer={<>
        <Button id="cluster/edit/cancel" name={t("Cancel")} effect="look" onPress={onClose} />
        <Button id="cluster/edit/preview" name={t("Create preview")} look="primary" effect="change" call="POST /api/cluster/host-changes"
          disabled={(!valid || !Object.keys(fields).length) && t("Change a valid name or the choice first.")} onPress={() => onPreview(fields)} />
      </>}>
      <div className="stack">
        <p className="mono small">{node.address}</p>
        <Field id="cluster/edit/name" name={t("OpsTend node name")} field="opstend-node-name" share="value" maxLength={39} value={name} onChange={setName} />
        {!managed(node) && <Switch id="cluster/edit/may-decide" name={t("May decide")} field="may-decide" on={may} onChange={setMay} />}
      </div>
    </Dialog>
  );
}

/** What removing a machine means, before the job is even prepared. */
function RemoveNode({ node, onClose, onPreview }: { node: Node; onClose: () => void; onPreview: () => Promise<ActionResult> }) {
  const t = useT();
  const { data, error } = useData<{ blockers: string[]; effects: string[]; warnings?: string[] }>(`/api/cluster/nodes/${encodeURIComponent(node.id)}/removal`);
  return (
    <Dialog id="cluster/remove" name={t("Remove {name} from the cluster", { name: node.name })} open onClose={onClose}
      footer={<>
        <Button id="cluster/remove/cancel" name={t("Cancel")} effect="look" onPress={onClose} />
        <Button id="cluster/remove/preview" name={t("Create preview")} look="danger" effect="change" call="POST /api/cluster/nodes/{}/remove"
          disabled={(!data || data.blockers.length > 0) && t("It cannot be removed right now.")} onPress={onPreview} />
      </>}>
      <p className="mono small">{node.address}</p>
      {error && <div className="banner warn" role="alert">{error}</div>}
      {!data && !error && <Loading />}
      {data?.blockers.map((b) => <div key={b} className="banner warn small">{b}</div>)}
      {data && <ul className="small">{data.effects.map((e) => <li key={e}>{e}</li>)}</ul>}
      {data?.warnings?.length ? <div className="banner warn small" data-testid="removal-votes">{data.warnings.map((w) => <p key={w}>{w}</p>)}</div> : null}
    </Dialog>
  );
}
