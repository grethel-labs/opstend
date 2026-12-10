import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { Card, Loading, useJobFlow } from "../components/ui";
import { useCan, useData, useT, useTn } from "../lib";

type Status = { initialized: boolean; sealed: boolean; progress: number; threshold: number; shares: number; version: string };
type State = {
  provider: "builtin" | "managed" | "external";
  address: string;
  host: string;
  unseal: "auto" | "manual" | "external";
  shares: number;
  threshold: number;
  active: boolean;
  has_credentials: boolean;
  secrets: { total: number; in_openbao: number; built_in: number };
  access_data: { purpose: string; title: string; count: number }[];
  shares_to_show: boolean;
  status: Status | null;
  problem: string;
  not_ready: string;
  setting_up: boolean;
  waiting: string[];
};

/** OpenBao holds the secrets of applications and services; OpsTend keeps only its own access data. */
export function SecretsSettings() {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const { data, error, reload } = useData<State>(isAdmin ? "/api/secrets" : null, []);
  const flow = useJobFlow();
  if (!isAdmin) return <div className="banner">{t("Only administrators can change where secrets are kept.")}</div>;
  if (error) return <div className="banner warn">{error}</div>;
  if (!data) return <Loading />;
  const updated = data.provider === "builtin";
  const where = updated
    ? t("Still in the built-in store, until they move into OpenBao")
    : data.provider === "managed"
      ? (data.host ? t("OpenBao, run by OpsTend on {host}", { host: data.host }) : t("OpenBao, run by OpsTend"))
      : t("Your own OpenBao or Vault");
  const left = data.active && data.secrets.built_in > 0;

  return (
    <>
      <Card title={t("Where secrets are kept")} sub={t("OpenBao holds the secrets of applications and services. OpsTend keeps only its own access data built in: what it needs to sign people in, reach and change hosts, notify, restore backups, and open or restore OpenBao.")}>
        <div className="stack" data-testid="secrets-where">
          <div className="row between"><b>{where}</b>{data.address && <span className="mono small">{data.address}</span>}</div>
          <p className="small muted">{tn("{n} secret of applications and services: {inside} in OpenBao, {builtin} still in the built-in store.", "{n} secrets of applications and services: {inside} in OpenBao, {builtin} still in the built-in store.", data.secrets.total, { n: data.secrets.total, inside: data.secrets.in_openbao, builtin: data.secrets.built_in })}</p>
          {data.setting_up && <div className="banner small">{t("OpsTend is setting OpenBao up; its job shows how far it is.")}</div>}
          {!data.setting_up && data.not_ready && <div className="banner warn small">{data.not_ready}</div>}
          {data.problem && <div className="banner warn small">{data.problem}</div>}
          {data.status && <p className="small">{data.status.sealed ? t("OpenBao is sealed.") : t("OpenBao is open.")} {data.status.version && <span className="muted">{data.status.version}</span>}</p>}
          {(left || (!data.active && data.address && data.has_credentials && !data.setting_up)) && (
            <div><button className="btn primary" onClick={() => flow.start(() => api.post<Job>("/api/secrets/move", { to: "openbao" }))}>{t("Move them into OpenBao")}</button></div>
          )}
        </div>
      </Card>
      {data.status?.sealed && <Unseal state={data} onDone={reload} />}
      {data.shares_to_show && <ShowShares onDone={reload} />}
      {data.provider === "managed" && data.active && <UnsealMode state={data} onDone={reload} />}
      {data.active && <NodeAccess />}
      {!data.active && !data.setting_up && <><RunOpenBao start={flow.start} updated={updated} /><ExternalOpenBao onDone={reload} /></>}
      <AccessData items={data.access_data} />
      {flow.dialog}
    </>
  );
}

/** What stays built in, and why: the rule, with counts, never a value. */
function AccessData({ items }: { items: State["access_data"] }) {
  const t = useT();
  return (
    <Card title={t("OpsTend's own access data")} sub={t("Kept built in, encrypted with the cluster's key, so that OpsTend can still work and repair OpenBao while OpenBao is down. Repairing or restoring OpenBao never needs OpenBao.")}>
      {items.length ? (
        <ul className="small" data-testid="access-data">{items.map((i) => <li key={i.purpose}>{t("{title}: {count}", { title: i.title, count: i.count })}</li>)}</ul>
      ) : <p className="small muted">{t("None yet.")}</p>}
    </Card>
  );
}

function RunOpenBao({ start, updated }: { start: (create: () => Promise<Job>) => void; updated: boolean }) {
  const t = useT();
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [host, setHost] = useState("");
  const [unseal, setUnseal] = useState<"auto" | "manual">("auto");
  const [shares, setShares] = useState(3);
  const [threshold, setThreshold] = useState(2);
  const usable = (hosts ?? []).filter((h) => h.platform === "linux");
  return (
    <Card title={t("Run OpenBao")} sub={updated
      ? t("OpsTend runs OpenBao as a system service, sealed and backed up like any application, and moves the secrets into it: one job you approve. Each secret is read back before it leaves the built-in store.")
      : t("OpsTend runs OpenBao as a system service, sealed and backed up like any application. It picks a host by itself unless you choose one.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); start(() => api.post<Job>("/api/secrets/openbao", { host: host || null, unseal, shares: unseal === "auto" ? 1 : shares, threshold: unseal === "auto" ? 1 : threshold })); }}>
        <label className="lbl">{t("Host")}
          <select className="field" name="openbao-host" value={host} onChange={(e) => setHost(e.target.value)}>
            <option value="">{t("Chosen by OpsTend")}</option>
            {usable.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select></label>
        <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
          <legend className="lbl">{t("After a restart, OpenBao is sealed. Who unseals it?")}</legend>
          <label className="chk"><input type="radio" name="openbao-unseal" checked={unseal === "auto"} onChange={() => setUnseal("auto")} />{t("OpsTend, by itself")}</label>
          <span className="help">{t("Convenient. Whoever takes over a controller of OpsTend can then open OpenBao too.")}</span>
          <label className="chk"><input type="radio" name="openbao-unseal" checked={unseal === "manual"} onChange={() => setUnseal("manual")} />{t("A person")}</label>
          <span className="help">{t("Safer. You get the unseal keys once to keep them; after a restart your phone hears about it, and you paste the keys on one page. OpsTend only passes them on.")}</span>
        </fieldset>
        {unseal === "manual" && (
          <div className="row">
            <label className="lbl" style={{ flex: 1 }}>{t("Key shares")}<input className="field" type="number" min={1} max={10} name="openbao-shares" value={shares} onChange={(e) => setShares(Number(e.target.value))} /></label>
            <label className="lbl" style={{ flex: 1 }}>{t("Needed to unseal")}<input className="field" type="number" min={1} max={shares} name="openbao-threshold" value={threshold} onChange={(e) => setThreshold(Number(e.target.value))} /></label>
          </div>
        )}
        <div><button className="btn primary" disabled={!usable.length}>{t("Prepare")}</button></div>
        {!usable.length && <p className="small muted">{t("No Linux host yet.")}</p>}
      </form>
    </Card>
  );
}

function ExternalOpenBao({ onDone }: { onDone: () => void }) {
  const t = useT();
  const [form, setForm] = useState({ address: "", ca_pem: "", role_id: "", secret_id: "" });
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const set = (k: keyof typeof form, v: string) => setForm({ ...form, [k]: v });
  async function save() {
    setNote(null);
    try {
      await api.put("/api/secrets/external", form);
      setNote({ ok: true, text: t("OpenBao works. Secrets already stored move into it in a job for you to approve.") });
      onDone();
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  return (
    <Card title={t("Use your own OpenBao or Vault")} sub={t("Instead of one OpsTend runs; then nothing is installed. OpsTend needs an AppRole that may create, read and delete under the KV version 2 mount \"opstend\". It is tried before it is saved.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label className="lbl">{t("Address")}<input className="field" name="external-address" placeholder="https://bao.example.org:8200" value={form.address} onChange={(e) => set("address", e.target.value)} /></label>
        <label className="lbl">{t("Certificate authority (PEM, if not a public one)")}<textarea className="field mono" rows={3} name="external-ca" value={form.ca_pem} onChange={(e) => set("ca_pem", e.target.value)} /></label>
        <div className="row">
          <label className="lbl" style={{ flex: 1 }}>Role ID<input className="field mono" name="external-role" autoComplete="off" value={form.role_id} onChange={(e) => set("role_id", e.target.value)} /></label>
          <label className="lbl" style={{ flex: 1 }}>Secret ID<input className="field mono" name="external-secret" type="password" autoComplete="off" value={form.secret_id} onChange={(e) => set("secret_id", e.target.value)} /></label>
        </div>
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <div><button className="btn">{t("Try and save")}</button></div>
      </form>
    </Card>
  );
}

function Unseal({ state, onDone }: { state: State; onDone: () => void }) {
  const t = useT();
  const tn = useTn();
  const [share, setShare] = useState("");
  const [status, setStatus] = useState<Status | null>(state.status);
  const [problem, setProblem] = useState("");
  async function give(body: { share?: string; reset?: boolean }) {
    setProblem("");
    try {
      const next = await api.post<Status>("/api/secrets/unseal", body);
      setStatus(next);
      setShare("");
      if (!next.sealed) onDone();
    } catch (e) {
      setProblem(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Unseal OpenBao")} sub={t("OpsTend passes each key on to OpenBao and keeps nothing of it.")}>
      <form className="stack" data-testid="unseal" onSubmit={(e) => { e.preventDefault(); give({ share }); }}>
        {state.waiting.length > 0 && <p className="small">{t("Waiting: {names}", { names: state.waiting.join(", ") })}</p>}
        <p className="small"><b>{tn("{progress} of {threshold} key given", "{progress} of {threshold} keys given", status?.threshold ?? state.threshold, { progress: status?.progress ?? 0, threshold: status?.threshold ?? state.threshold })}</b></p>
        <label className="lbl">{t("Unseal key")}<input className="field mono" name="unseal-share" type="password" autoComplete="off" value={share} onChange={(e) => setShare(e.target.value)} /></label>
        {problem && <div className="banner warn small">{problem}</div>}
        <div className="row"><button className="btn primary" disabled={!share.trim()}>{t("Give this key")}</button><button type="button" className="btn" onClick={() => give({ reset: true })}>{t("Start over")}</button></div>
      </form>
    </Card>
  );
}

function ShowShares({ onDone }: { onDone: () => void }) {
  const t = useT();
  const [shares, setShares] = useState<string[] | null>(null);
  return (
    <Card title={t("Your unseal keys")} sub={t("Shown once. Keep them apart - for example with different people or in different password managers. Without enough of them, OpenBao cannot be opened again after a restart.")}>
      {shares ? (
        <div className="stack">
          <ol className="mono small" data-testid="unseal-shares">{shares.map((s) => <li key={s}>{s}</li>)}</ol>
          <div><button className="btn" onClick={onDone}>{t("I have kept them")}</button></div>
        </div>
      ) : (
        <div><button className="btn primary" onClick={async () => setShares((await api.post<{ shares: string[] }>("/api/secrets/shares", {})).shares)}>{t("Show the unseal keys once")}</button></div>
      )}
    </Card>
  );
}

function UnsealMode({ state, onDone }: { state: State; onDone: () => void }) {
  const t = useT();
  const tn = useTn();
  const [keys, setKeys] = useState("");
  const [problem, setProblem] = useState("");
  async function change(unseal: "auto" | "manual") {
    setProblem("");
    try {
      await api.put("/api/secrets/unseal-mode", { unseal, shares: keys.split(/\s+/).filter(Boolean) });
      setKeys("");
      onDone();
    } catch (e) {
      setProblem(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Unsealing after a restart")}>
      <div className="stack">
        <p className="small">{state.unseal === "auto" ? t("OpsTend unseals OpenBao by itself.") : t("A person unseals OpenBao; your phone hears about it.")}</p>
        {state.unseal === "auto" ? (
          <div><button className="btn" onClick={() => change("manual")}>{t("Let a person unseal it")}</button></div>
        ) : (
          <>
            <label className="lbl">{tn("To let OpsTend do it again, give {count} unseal key", "To let OpsTend do it again, give {count} unseal keys", state.threshold)}<textarea className="field mono" rows={2} name="mode-shares" value={keys} onChange={(e) => setKeys(e.target.value)} /></label>
            <div><button className="btn" onClick={() => change("auto")} disabled={!keys.trim()}>{t("Let OpsTend unseal it")}</button></div>
          </>
        )}
        {problem && <div className="banner warn small">{problem}</div>}
      </div>
    </Card>
  );
}

type GrantDoc = { node: string; area: string; access: "read" | "write"; reason: string; by: string; at: number };
type Access = { nodes: { node: string; name: string; external: boolean; applications: string[]; grants: GrantDoc[] }[]; state: { ready?: boolean; problem?: string } };

/** What each node may read in OpenBao: its applications' secrets by itself, more only if a person grants it. */
function NodeAccess() {
  const t = useT();
  const { data, reload } = useData<Access>("/api/secrets/access", []);
  const [form, setForm] = useState({ node: "", area: "", access: "read" as "read" | "write", reason: "" });
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  if (!data) return <Loading />;
  const chosen = data.nodes.find((n) => n.node === (form.node || data.nodes[0]?.node));
  async function grant() {
    setNote(null);
    try {
      await api.post("/api/secrets/grants", { ...form, node: form.node || data!.nodes[0]?.node });
      setForm({ ...form, area: "", reason: "" });
      reload();
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  async function revoke(g: GrantDoc) {
    await api.post("/api/secrets/grants/remove", { node: g.node, area: g.area });
    setNote({ ok: true, text: t("Taken away. What the node read before may still be on it - change those secrets if that matters.") });
    reload();
  }
  return (
    <Card title={t("Access per node")} sub={t("Each node signs in to OpenBao with its own certificate and reads the secrets of the applications on its machine itself; that moves with them. Anything more, a person grants here. OpenBao writes down every use.")} flush>
      {data.state.problem && <div className="banner warn small">{t("OpenBao does not let OpsTend set up the access of nodes: {reason}. Until then the leading node passes secrets on.", { reason: data.state.problem })}</div>}
      <div className="table-wrap" tabIndex={0}><table>
        <thead><tr><th>{t("Node")}</th><th>{t("By itself")}</th><th>{t("Granted")}</th></tr></thead>
        <tbody>{data.nodes.map((n) => (
          <tr key={n.node}>
            <td><b>{n.name}</b>{n.external && <span className="pill warn plain small"> {t("other site")}</span>}</td>
            <td className="small">{n.applications.length ? n.applications.join(", ") : <span className="muted">–</span>}</td>
            <td className="small">{n.grants.length ? n.grants.map((g) => (
              <div key={g.area} className="row">
                <span className="mono">{g.area}</span> <span className="muted">{g.access === "write" ? t("read and change") : t("read")}</span>
                <button className="btn small" onClick={() => revoke(g)} aria-label={t("Take {area} away from {node}", { area: g.area, node: n.name })}>{t("Take away")}</button>
              </div>
            )) : <span className="muted">–</span>}</td>
          </tr>
        ))}</tbody>
      </table></div>
      <form className="stack body" onSubmit={(e) => { e.preventDefault(); grant(); }}>
        <div className="row">
          <label className="lbl" style={{ flex: 1 }}>{t("Node")}
            <select className="field" name="grant-node" value={form.node || data.nodes[0]?.node || ""} onChange={(e) => setForm({ ...form, node: e.target.value })}>
              {data.nodes.map((n) => <option key={n.node} value={n.node}>{n.name}</option>)}
            </select></label>
          <label className="lbl" style={{ flex: 2 }}>{t("Area")}<input className="field mono" name="grant-area" placeholder="shared/backup/" value={form.area} onChange={(e) => setForm({ ...form, area: e.target.value })} /></label>
          <label className="lbl" style={{ flex: 1 }}>{t("May")}
            <select className="field" name="grant-access" value={form.access} onChange={(e) => setForm({ ...form, access: e.target.value as "read" | "write" })}>
              <option value="read">{t("read")}</option><option value="write">{t("read and change")}</option>
            </select></label>
        </div>
        <label className="lbl">{t("Why")}<input className="field" name="grant-reason" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} /></label>
        {chosen?.external && <div className="banner warn small">{t("This node is at another site. Whoever takes it over can read what you grant it.")}</div>}
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <div><button className="btn" disabled={!form.area.trim()}>{t("Grant")}</button></div>
      </form>
    </Card>
  );
}
