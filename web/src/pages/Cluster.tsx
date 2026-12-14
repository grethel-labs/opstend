import { useState } from "react";
import { api, type Job } from "../api";
import { Card, Dialog, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { ConnectNode } from "../components/ConnectNode";
import { gb, go, useCan, useData, useLang, useRoute, useT, when } from "../lib";

type Node = { id: string; name: string; address: string; version: string; state: string; voter: boolean; half_vote?: boolean; site: string; labels: Record<string, string>; last_seen: string; capacity: { cpu_cores: number; memory_mb: number }; usage: { cpu_pct: number | null; memory_mb: number | null } };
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
        <Card title={t("Leader")}><b>{names[data.raft.leader ?? ""] ?? data.raft.leader ?? "–"}</b><div className="muted small">Term {data.raft.term}</div></Card>
        <Card title={t("Voter")}><b className="num">{data.raft.voters.length}</b><div className="muted small">{data.raft.weak
          ? t("{name} has half a vote, so there is never a tie", { name: names[data.raft.weak] ?? data.raft.weak })
          : t("Majority: {v_2_1}", { v_2_1: Math.floor(data.raft.voters.length / 2) + 1 })}</div></Card>
        <Card title={t("Nodes")}><b className="num">{data.nodes.length}</b><div className="muted small">{data.nodes.filter((n) => n.state === "healthy").length} {t("healthy")}</div></Card>
        <Card title={t("Discovered")}><b className="num">{data.candidates.length}</b><div className="muted small">{t("waiting to join")}</div></Card>
      </div>
      <Card title={t("Nodes")} flush>
        <div className="table-wrap" tabIndex={0}><table>
          <thead><tr><th>{t("Node")}</th><th>{t("Roles")}</th><th className="hide-sm">{t("Architecture")}</th><th className="hide-sm">{t("Resources")}</th><th>Version</th><th>{t("State")}</th><th>{t("May decide")}</th>{isAdmin && <th><span className="sr-only">{t("Remove")}</span></th>}</tr></thead>
          <tbody>{data.nodes.map((n) => (
            <tr key={n.id}>
              <td><b>{n.name}</b>{n.voter && <span className="pill info plain" style={{ marginLeft: 6 }}>{data.raft.weak === n.id ? t("Half vote") : t("Voter")}</span>}<span className="sub">{n.address} · {n.site}</span></td>
              <td className="small">{Object.entries(a).filter(([, ids]) => ids.includes(n.id)).map(([r]) => r).join(", ") || "–"}</td>
              <td className="hide-sm">{n.labels.arch ?? "–"}</td>
              <td className="hide-sm num small">{n.capacity.cpu_cores} CPU · {gb(n.capacity.memory_mb)}</td>
              <td className="num">{n.version}</td>
              <td><Pill state={n.state} /><span className="sub">{when(n.last_seen, lang)}</span></td>
              <td className="small">
                {managed(n)
                  ? <span className="muted">{t("No, only managed")}</span>
                  : isAdmin
                    ? <button className="btn small" onClick={() => setChoosing(n)} aria-label={`${t("May {name} be a controller?", { name: n.name })} ${n.labels.voter === "no" ? t("No") : t("Yes")}`}>{n.labels.voter === "no" ? t("No") : t("Yes")}</button>
                    : n.labels.voter === "no" ? t("No") : t("Yes")}
              </td>
              {isAdmin && <td><div className="row">
                <button className="btn small ghost" onClick={() => go(`/cluster?operation=edit&node=${encodeURIComponent(n.id)}`)}>{t("Edit")}</button>
                <button className="btn small ghost" onClick={() => go(`/cluster?operation=remove&node=${encodeURIComponent(n.id)}`)}>{t("Remove")}</button>
              </div></td>}
            </tr>
          ))}</tbody>
        </table></div>
      </Card>
      {data.if_fails && data.if_fails.length > 1 && (
        <Card title={t("If a node fails")} flush>
          {data.if_fails.map((o) => <div key={o.node} className="item small" data-testid="if-fails">{o.text}</div>)}
          {data.raft.voters.length > 1 && <div className="item muted small">{t("To confirm that a node may continue without the others, stop OpsTend on it and run sudo opstend recovery quorum there. Do this only when the others are gone for good.")}</div>}
        </Card>
      )}
      {isAdmin && route.params.has("node") && !target && <div className="banner warn">{t("Unknown node")}</div>}
      {target && operation === "edit" && <EditNode key={route.params.toString()} node={target}
        name={route.params.get("name")} controller={route.params.get("controller")} onClose={close}
        onPreview={(fields) => { close(); void flow.start(() => api.post<Job>("/api/cluster/host-changes", { operation: "edit", target: target.id, ...fields })); }} />}
      {target && operation === "remove" && <RemoveNode node={target} onClose={close}
        onPreview={() => { close(); void flow.start(() => api.post<Job>(`/api/cluster/nodes/${encodeURIComponent(target.id)}/remove`, {})); }} />}
      {flow.dialog}
      {choosing && <ChooseController node={choosing} onClose={() => setChoosing(null)} onDone={() => { setChoosing(null); reload(); }} />}
      <Card title={t("Role placement")} flush>
        {data.roles.map((r) => (
          <div key={r.name} className="item">
            <div className="row between"><b>{r.name}</b><span className="small">{(a[r.name] ?? []).map((id) => names[id] ?? id).join(", ") || <span className="pill bad plain">{t("not placed")}</span>}</span></div>
            <span className="muted small">{t(r.description)} · {data.placement.reasons?.[r.name] ?? ""}</span>
          </div>
        ))}
      </Card>
      <Card title={t("New nodes and systems")} sub={t("Found through beacons and scans of private networks")} flush>
        {data.candidates.length === 0 ? (
          <Empty>
            {t("No new systems found. New nodes appear here as soon as the OpsTend agent runs there.")}
            <div className="mono small" style={{ marginTop: 8 }}>curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh</div>
          </Empty>
        ) : data.candidates.map((c) => (
          <div key={c.address + c.kind} className="item"><b>{c.name ?? c.address}</b><span className="muted small">{c.kind} · {c.address}</span></div>
        ))}
      </Card>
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
  const apply = async () => {
    try {
      await api.put(`/api/cluster/nodes/${encodeURIComponent(node.id)}/controller`, { may });
      onDone();
    } catch (e) {
      setFailed(String((e as Error).message));
    }
  };
  return (
    <Dialog open onClose={onClose} title={may ? t("Let {name} be a controller", { name: node.name }) : t("Never let {name} be a controller", { name: node.name })}
      footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn primary" disabled={!data || data.blockers.length > 0} onClick={apply}>{t("Apply")}</button></>}>
      <div className="stack">
        {(error || failed) && <div className="banner warn small">{error || failed}</div>}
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
  node: Node; name: string | null; controller: string | null; onClose: () => void; onPreview: (edit: NodeEdit) => void;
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
    <Dialog open onClose={onClose} title={t("Edit {name}", { name: node.name })}
      footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn primary" disabled={!valid || !Object.keys(fields).length} onClick={() => onPreview(fields)}>{t("Create preview")}</button></>}>
      <div className="stack">
        <p className="mono small">{node.address}</p>
        <label className="lbl">{t("OpsTend node name")}<input className="field" name="opstend-node-name" maxLength={39} value={name} onChange={(e) => setName(e.target.value)} /></label>
        {!managed(node) && <label className="chk"><input type="checkbox" name="may-decide" checked={may} onChange={(e) => setMay(e.target.checked)} />{t("May decide")}</label>}
      </div>
    </Dialog>
  );
}

/** What removing a machine means, before the job is even prepared. */
function RemoveNode({ node, onClose, onPreview }: { node: Node; onClose: () => void; onPreview: () => void }) {
  const t = useT();
  const { data, error } = useData<{ blockers: string[]; effects: string[]; warnings?: string[] }>(`/api/cluster/nodes/${encodeURIComponent(node.id)}/removal`);
  return (
    <>
      <Dialog open onClose={onClose} title={t("Remove {name} from the cluster", { name: node.name })}
        footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn danger" disabled={!data || data.blockers.length > 0} onClick={onPreview}>{t("Create preview")}</button></>}>
        <p className="mono small">{node.address}</p>
        {error && <div className="banner warn">{error}</div>}
        {!data && !error && <Loading />}
        {data?.blockers.map((b) => <div key={b} className="banner warn small">{b}</div>)}
        {data && <ul className="small">{data.effects.map((e) => <li key={e}>{e}</li>)}</ul>}
        {data?.warnings?.length ? <div className="banner warn small" data-testid="removal-votes">{data.warnings.map((w) => <p key={w}>{w}</p>)}</div> : null}
      </Dialog>
    </>
  );
}
