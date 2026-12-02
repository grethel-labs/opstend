import { useState } from "react";
import { api, type Job } from "../api";
import { Card, Dialog, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { ConnectNode } from "../components/ConnectNode";
import { gb, useCan, useData, useLang, useT, when } from "../lib";

type Node = { id: string; name: string; address: string; version: string; state: string; voter: boolean; site: string; labels: Record<string, string>; last_seen: string; capacity: { cpu_cores: number; memory_mb: number }; usage: { cpu_pct: number | null; memory_mb: number | null } };
type Data = {
  raft: { id: string; role: string; term: number; leader: string | null; voters: string[]; commit_index: number };
  nodes: Node[];
  placement: { assignments?: Record<string, string[]>; reasons?: Record<string, string>; unplaced?: Record<string, string> };
  roles: { name: string; description: string }[];
  candidates: { address: string; kind: string; name: string | null; detail: Record<string, string> }[];
};

export function Cluster() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Data>("/api/cluster");
  const [removing, setRemoving] = useState<Node | null>(null);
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
        <Card title={t("Voter")}><b className="num">{data.raft.voters.length}</b><div className="muted small">{t("Majority: {v_2_1}", { v_2_1: Math.floor(data.raft.voters.length / 2) + 1 })}</div></Card>
        <Card title={t("Nodes")}><b className="num">{data.nodes.length}</b><div className="muted small">{data.nodes.filter((n) => n.state === "healthy").length} {t("healthy")}</div></Card>
        <Card title={t("Discovered")}><b className="num">{data.candidates.length}</b><div className="muted small">{t("waiting to join")}</div></Card>
      </div>
      <Card title={t("Nodes")} flush>
        <div className="table-wrap" tabIndex={0}><table>
          <thead><tr><th>{t("Node")}</th><th>{t("Roles")}</th><th className="hide-sm">{t("Architecture")}</th><th className="hide-sm">{t("Resources")}</th><th>Version</th><th>{t("State")}</th><th>{t("May decide")}</th>{isAdmin && <th><span className="sr-only">{t("Remove")}</span></th>}</tr></thead>
          <tbody>{data.nodes.map((n) => (
            <tr key={n.id}>
              <td><b>{n.name}</b>{n.voter && <span className="pill info plain" style={{ marginLeft: 6 }}>Voter</span>}<span className="sub">{n.address} · {n.site}</span></td>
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
              {isAdmin && <td><button className="btn small ghost" onClick={() => setRemoving(n)}>{t("Remove")}</button></td>}
            </tr>
          ))}</tbody>
        </table></div>
      </Card>
      {removing && <RemoveNode node={removing} onClose={() => setRemoving(null)} />}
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

/** What removing a machine means, before the job is even prepared. */
function RemoveNode({ node, onClose }: { node: Node; onClose: () => void }) {
  const t = useT();
  const flow = useJobFlow();
  const { data, error } = useData<{ blockers: string[]; effects: string[] }>(`/api/cluster/nodes/${encodeURIComponent(node.id)}/removal`);
  return (
    <>
      <Dialog open onClose={onClose} title={t("Remove {name} from the cluster", { name: node.name })}
        footer={<><button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn danger" disabled={!data || data.blockers.length > 0} onClick={() => { onClose(); flow.start(() => api.post<Job>(`/api/cluster/nodes/${encodeURIComponent(node.id)}/remove`, {})); }}>{t("Create preview")}</button></>}>
        {error && <div className="banner warn">{error}</div>}
        {!data && !error && <Loading />}
        {data?.blockers.map((b) => <div key={b} className="banner warn small">{b}</div>)}
        {data && <ul className="small">{data.effects.map((e) => <li key={e}>{e}</li>)}</ul>}
      </Dialog>
      {flow.dialog}
    </>
  );
}
