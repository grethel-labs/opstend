import { useState } from "react";
import { ConfirmYourself } from "./Users";
import { api, type Job } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { useCan, useData, useLang, useT, when, useTn } from "../lib";

export type Target = { kind: "s3" | "sftp"; endpoint: string; bucket: string; prefix: string; region: string; host: string; port: number; user: string; path: string; host_key: string };
type Keep = { daily: number; weekly: number; monthly: number };
type State = {
  configured: { target: Target; where: string; keep: Keep; set_at: string } | null;
  applications: { workload: string; name: string; backup: string | null; outside: string | null; at: string | null; error: string; verified: string | null; verify_failed: { at: string; error: string } | null }[];
  state: { state: string | null; at: string | null; error: string; verified: string | null; verify_failed: { at: string; error: string } | null } | null;
};
type Copied = { snapshot: string; time: string; workload: string; backup: string; name: string | null; listed: boolean };

export type StorageSecrets = { password: string; access_key: string; secret_key: string; ssh_key: string };
export const EMPTY: Target = { kind: "s3", endpoint: "", bucket: "", prefix: "opstend", region: "", host: "", port: 22, user: "", path: "", host_key: "" };

/** Backups outside your own machines: where to, and what is there. */
export function Offsite() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<State>(isAdmin ? "/api/offsite" : null, ["job", "tick"]);
  const [editing, setEditing] = useState(false);
  const [made, setMade] = useState<string | null>(null);
  const flow = useJobFlow();
  if (!isAdmin) return <div className="banner">{t("Only administrators can manage backups outside the fleet.")}</div>;
  if (!data) return <Loading />;
  const set = data.configured;
  return (
    <>
      <Card title={t("Backups outside the fleet")} sub={t("A copy of every application's newest backup in storage somewhere else, encrypted before it leaves your machines. Only what is new is sent.")}>
        <div className="stack">
          {made && (
            <div className="stack">
              <div className="banner warn small">{t("This is the password of the new repository. It is shown only now. Keep it with your recovery code: with it, the copies can be read even without OpsTend.")}</div>
              <Copy value={made} label={t("Repository password")} />
              <div><button className="btn primary" onClick={() => setMade(null)}>{t("I have saved it")}</button></div>
            </div>
          )}
          {set && !editing && (
            <>
              <div>{t("Copies go to {where}.", { where: set.where })}</div>
              <div className="muted small">{tn("Kept for each application: {daily} daily, {weekly} weekly and {monthly} monthly copy.", "Kept for each application: {daily} daily, {weekly} weekly and {monthly} monthly copies.", set.keep.monthly, set.keep)}</div>
              <div className="row">
                <button className="btn" onClick={() => setEditing(true)}>{t("Change")}</button>
                <button className="btn ghost" onClick={async () => { await api.del("/api/offsite"); reload(); }}>{t("Stop copying")}</button>
              </div>
            </>
          )}
          {!set && !editing && (
            <>
              <div className="banner warn small">{t("Backups only exist on your own machines. If they are all lost, so are the backups.")}</div>
              <div><button className="btn primary" onClick={() => setEditing(true)}>{t("Set up storage")}</button></div>
            </>
          )}
          {editing && <SetUpForm current={set} onCancel={() => setEditing(false)} onSaved={(password) => { setEditing(false); setMade(password); reload(); }} />}
        </div>
      </Card>
      {set && (
        <Card title={t("Newest backup of each application")} flush>
          {data.applications.length === 0 && <Empty>{t("No application keeps data.")}</Empty>}
          {data.applications.map((a) => (
            <div key={a.workload} className="item small">
              <div className="row between">
                <b>{a.name}</b>
                {a.outside === "copied" ? <Pill state="ok">{t("Outside")}</Pill> : a.outside === "failed" ? <Pill state="failed">{t("failed")}</Pill> : <Pill state="waiting">{t("Waiting")}</Pill>}
              </div>
              <span className="muted">{a.backup ? t("Backup from {when}", { when: when(a.backup, lang) }) : t("No backup yet.")}</span>
              {a.outside === "failed" && <span>{a.error}</span>}
              {a.outside === "copied" && (
                <div className="row between">
                  <span className={a.verify_failed && (!a.verified || a.verify_failed.at > a.verified) ? "" : "muted"}>
                    {a.verify_failed && (!a.verified || a.verify_failed.at > a.verified)
                      ? t("The check of this copy did not pass: {reason}", { reason: a.verify_failed.error })
                      : a.verified ? t("Read back and checked {when}", { when: when(a.verified, lang) }) : t("Not read back and checked yet")}
                  </span>
                  <button className="btn small" onClick={() => flow.start(() => api.post<Job>("/api/offsite/verify", { workload: a.workload }))}>{t("Check now")}</button>
                </div>
              )}
            </div>
          ))}
        </Card>
      )}
      {set && data.state && (
        <Card title={t("OpsTend's own copy outside")} flush>
          <div className="item small">
            <span className="muted">
              {data.state.state === "failed" ? t("It could not go outside: {reason}", { reason: data.state.error })
                : data.state.verified ? t("Read back and checked {when}", { when: when(data.state.verified, lang) })
                  : t("Not read back and checked yet")}
            </span>
            {data.state.verify_failed && (!data.state.verified || data.state.verify_failed.at > data.state.verified) && <span>{t("The check of this copy did not pass: {reason}", { reason: data.state.verify_failed.error })}</span>}
          </div>
        </Card>
      )}
      {set && <Copies />}
      {flow.dialog}
    </>
  );
}

function SetUpForm({ current, onCancel, onSaved }: { current: State["configured"]; onCancel: () => void; onSaved: (password: string | null) => void }) {
  const t = useT();
  const [target, setTarget] = useState<Target>(current?.target ?? EMPTY);
  const [keep, setKeep] = useState<Keep>(current?.keep ?? { daily: 7, weekly: 4, monthly: 6 });
  const [secret, setSecret] = useState<StorageSecrets>({ password: "", access_key: "", secret_key: "", ssh_key: "" });
  const [mine, setMine] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const done = await api.put<{ password: string | null }>("/api/offsite", { settings: { target, keep }, your_password: mine, ...secret });
      onSaved(done.password);
    } catch (err) {
      setError(String((err as Error).message));
    }
    setBusy(false);
  };
  return (
    <form className="stack" onSubmit={save}>
      {error && <div className="banner warn small">{error}</div>}
      <StorageFields target={target} onTarget={setTarget} secret={secret} onSecret={setSecret} unchanged={!!current} />
      {target.kind === "s3" && <p className="small muted">{t("Safest: a key that may not delete, and object lock on the bucket. Then even somebody who takes over a node cannot destroy older copies.")}</p>}
      <div className="row">
        {(["daily", "weekly", "monthly"] as const).map((k) => (
          <label key={k} className="lbl">{{ daily: t("Daily copies"), weekly: t("Weekly copies"), monthly: t("Monthly copies") }[k]}
            <input className="field" type="number" min={0} max={240} name={`offsite-keep-${k}`} value={keep[k]} onChange={(e) => setKeep({ ...keep, [k]: Number(e.target.value) })} /></label>
        ))}
      </div>
      <label className="lbl">{t("Password of an existing repository (empty: OpsTend makes one)")}<input className="field" type="password" autoComplete="off" name="offsite-password" placeholder={current ? t("unchanged") : ""} value={secret.password} onChange={(e) => setSecret({ ...secret, password: e.target.value })} /></label>
      <ConfirmYourself name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div className="row">
        <button className="btn primary" disabled={busy || !mine}>{busy ? t("Trying the storage …") : t("Check and save")}</button>
        <button type="button" className="btn ghost" onClick={onCancel}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

/** Where the storage is and how to log in: the same fields wherever storage outside is named. */
export function StorageFields({ target, onTarget, secret, onSecret, unchanged = false }: {
  target: Target; onTarget: (target: Target) => void; secret: StorageSecrets; onSecret: (secret: StorageSecrets) => void; unchanged?: boolean;
}) {
  const t = useT();
  const field = (name: keyof Target, label: string, placeholder = "") => (
    <label className="lbl">{label}<input className="field" name={`offsite-${name}`} placeholder={placeholder} value={String(target[name])}
      onChange={(e) => onTarget({ ...target, [name]: name === "port" ? Number(e.target.value) : e.target.value })} /></label>
  );
  const hidden = (name: keyof StorageSecrets, label: string) => (
    <label className="lbl">{label}<input className="field" type="password" autoComplete="off" name={`offsite-${name}`} placeholder={unchanged ? t("unchanged") : ""} value={secret[name]} onChange={(e) => onSecret({ ...secret, [name]: e.target.value })} /></label>
  );
  return (
    <>
      <div className="seg" role="group" aria-label={t("Kind of storage")}>
        {(["s3", "sftp"] as const).map((k) => <button type="button" key={k} aria-pressed={target.kind === k} onClick={() => onTarget({ ...target, kind: k })}>{k === "s3" ? "S3" : "SFTP"}</button>)}
      </div>
      {target.kind === "s3" ? (
        <>
          {field("endpoint", t("Server address"), "https://s3.example.com")}
          {field("bucket", "Bucket")}
          {field("prefix", t("Folder"))}
          {field("region", t("Region (only if your provider asks for one)"))}
          {hidden("access_key", t("Access key"))}
          {hidden("secret_key", t("Secret key"))}
        </>
      ) : (
        <>
          {field("host", t("Server"))}
          {field("port", "Port")}
          {field("user", t("User name"))}
          {field("path", t("Folder"), "/srv/opstend")}
          {field("host_key", t("The server's host key"), "ssh-ed25519 AAAA…")}
          <p className="small muted">{t("On the server, `cat /etc/ssh/ssh_host_ed25519_key.pub` shows it. OpsTend connects only to a server with exactly this key.")}</p>
          <label className="lbl">{t("Private SSH key")}<textarea className="field mono" rows={5} name="offsite-ssh_key" placeholder={unchanged ? t("unchanged") : "-----BEGIN OPENSSH PRIVATE KEY-----"} value={secret.ssh_key} onChange={(e) => onSecret({ ...secret, ssh_key: e.target.value })} /></label>
        </>
      )}
    </>
  );
}

/** What the storage holds, asked there when wanted. */
function Copies() {
  const t = useT();
  const lang = useLang();
  const flow = useJobFlow();
  const [copies, setCopies] = useState<Copied[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const look = async () => {
    setBusy(true);
    setError(null);
    try {
      setCopies(await api.get<Copied[]>("/api/offsite/copies"));
    } catch (e) {
      setError(String((e as Error).message));
    }
    setBusy(false);
  };
  return (
    <Card title={t("What is there")} sub={t("To get data back when the machine that kept a backup is gone: bring a copy back, then restore it on the application's page.")}
      action={<button className="btn small" disabled={busy} onClick={look}><Icon name="search" size={14} />{busy ? t("Looking …") : t("Look")}</button>} flush>
      {error && <div className="banner warn small">{error}</div>}
      {copies?.length === 0 && <Empty>{t("No copy yet.")}</Empty>}
      {copies?.map((c) => (
        <div key={c.snapshot} className="item small">
          <div className="row between">
            <span><b>{c.name ?? c.workload}</b> <span className="muted">· {new Date(c.time).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</span></span>
            <button className="btn small" onClick={() => flow.start(() => api.post<Job>("/api/offsite/fetch", { workload: c.workload, snapshot: c.snapshot }))}>{t("Bring back")}</button>
          </div>
          <span className="muted mono">{c.snapshot.slice(0, 12)}{c.listed ? "" : ` · ${t("no longer listed here")}`}</span>
        </div>
      ))}
      {flow.dialog}
    </Card>
  );
}
