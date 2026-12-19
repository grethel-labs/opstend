import { useState } from "react";
import { ConfirmYourself } from "./Users";
import { api, ApiError, type Job } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, useJobFlow } from "../components/ui";
import { useCan, useData, useLang, useSession, useT, useTn, when } from "../lib";

export type Kind = "s3" | "sftp" | "webdav" | "internxt" | "rclone" | "rest";
export type Target = {
  kind: Kind; endpoint: string; bucket: string; prefix: string; region: string; host: string; port: number; user: string; path: string; host_key: string;
  url: string; vendor: string; email: string; cacert: string;
};
/** The secrets of every kind in one place; `code` is the two-factor code of Internxt. */
export type StorageSecrets = { password: string; access_key: string; secret_key: string; ssh_key: string; login: string; remote: string; code: string };
export const EMPTY: Target = {
  kind: "s3", endpoint: "", bucket: "", prefix: "opstend", region: "", host: "", port: 22, user: "", path: "", host_key: "",
  url: "", vendor: "nextcloud", email: "", cacert: "",
};
export const NO_SECRETS: StorageSecrets = { password: "", access_key: "", secret_key: "", ssh_key: "", login: "", remote: "", code: "" };

/** The settings each kind uses; the API refuses any others. */
const KEYS: Record<Kind, (keyof Target)[]> = {
  s3: ["endpoint", "bucket", "prefix", "region"],
  sftp: ["host", "port", "user", "path", "host_key"],
  webdav: ["url", "vendor", "user", "path"],
  internxt: ["email", "path"],
  rclone: ["path"],
  rest: ["url", "path", "cacert", "user"],
};
const KINDS: [Kind, string][] = [["s3", "S3"], ["sftp", "SFTP"], ["webdav", "WebDAV"], ["internxt", "Internxt"], ["rclone", "rclone"], ["rest", "REST server"]];
const VENDORS = ["nextcloud", "owncloud", "infinitescale", "sharepoint-ntlm", "rclone", "other"];

type Keep = { daily: number; weekly: number; monthly: number };
type Checked = { ok?: boolean; at?: string; reachable_from?: string[]; errors?: Record<string, string>; free_bytes?: number; total_bytes?: number };
type Location = {
  id: string; name: string; kind: Kind; target: Partial<Target>; where: string; use: string; append_only: boolean;
  own_repository_key: boolean; needs_sign_in: boolean; checked: Checked; created_at: string;
};
type BackupTarget = { location: string; keep: Keep };
type CopyState = { state: string; at: string | null; error: string; verified?: string; verify_failed?: { at: string; error: string } };
type State = {
  locations: Location[];
  rules: { backup_targets: BackupTarget[] };
  applications: { workload: string; name: string; backup: string | null; copies: Record<string, CopyState> }[];
};
type Copied = { snapshot: string; time: string; workload: string; backup: string; name: string | null; listed: boolean };

const DAY = 24 * 3600 * 1000;
const LOW_SPACE = 0.1;
const olderThanADay = (iso: string) => Date.now() - new Date(iso).getTime() > DAY;

/** Where a storage is, in words, from the settings of the page that names it. */
export function whereIs(target: Partial<Target>): string {
  switch (target.kind) {
    case "s3": return `${target.endpoint}/${target.bucket}`;
    case "sftp": return `${target.user}@${target.host}:${target.path}`;
    case "internxt": return `${target.email}:${target.path ?? ""}`;
    case "rclone": return String(target.path ?? "");
    default: return `${target.url}${target.path ? `/${String(target.path).replace(/^\/+/, "")}` : ""}`;
  }
}

function size(bytes: number) {
  if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(1)} TB`;
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${Math.round(bytes / 1e6)} MB`;
  return `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

/** The share of a location that is free, when its last test could tell. */
function freeShare(c: Checked): number | null {
  return typeof c.free_bytes === "number" && typeof c.total_bytes === "number" && c.total_bytes > 0 ? Math.max(c.free_bytes, 0) / c.total_bytes : null;
}

/** What the API says a change needs more: `code` (the Internxt sign-in code) or `password` (of the repository that is there). */
function needs(err: unknown): string {
  const detail = (err as ApiError).body?.detail as { need?: string } | string | undefined;
  return typeof detail === "object" ? detail?.need ?? "" : "";
}
const needsCode = (err: unknown) => needs(err) === "code";
function sayings(err: unknown): string {
  const detail = (err as ApiError).body?.detail as { detail?: string } | string | undefined;
  return typeof detail === "object" && detail?.detail ? detail.detail : String((err as Error).message);
}

/** Storage locations, the backup targets among them, and where each backup has been copied. */
export function StorageSettings() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<State>(isAdmin ? "/api/storage" : null, ["job", "tick"]);
  const [form, setForm] = useState<"new" | Location | null>(null);
  const [made, setMade] = useState<string | null>(null);
  if (!isAdmin) return <div className="banner">{t("Only administrators can manage backups outside the fleet.")}</div>;
  if (!data) return <Loading />;
  const names = Object.fromEntries(data.locations.map((l) => [l.id, l.name]));
  return (
    <>
      <Card title={t("Storage locations")} sub={t("Where copies of your backups can go, encrypted before they leave your machines. Only what is new is sent.")}
        action={!form && <button className="btn small primary" onClick={() => setForm("new")}><Icon name="plus" size={14} />{t("Add storage")}</button>}
        flush={data.locations.length > 0 && !form && !made}>
        <div className="stack">
          {made && (
            <div className="stack" data-testid="new-repository-password">
              <div className="banner warn small">{t("This is the password of the new repository. It is shown only now. Keep it with your recovery code: with it, the copies can be read even without OpsTend.")}</div>
              <Copy value={made} label={t("Repository password")} />
              <div><button className="btn primary" onClick={() => setMade(null)}>{t("I have saved it")}</button></div>
            </div>
          )}
          {data.locations.length === 0 && !form && <div className="banner warn small">{t("Backups only exist on your own machines. If they are all lost, so are the backups.")}</div>}
          {form && <LocationForm current={form === "new" ? null : form} onCancel={() => setForm(null)} onSaved={(password) => { setForm(null); if (password) setMade(password); reload(); }} />}
        </div>
        {data.locations.length > 0 && !form && !made && <Locations data={data} reload={reload} onEdit={setForm} />}
      </Card>
      {data.locations.length > 0 && <Rules data={data} names={names} reload={reload} />}
      {data.locations.length > 0 && <Applications data={data} />}
      {data.locations.length > 0 && <Copies targets={data.rules.backup_targets.map((x) => ({ id: x.location, name: names[x.location] ?? x.location }))} />}
    </>
  );
}

function Locations({ data, reload, onEdit }: { data: State; reload: () => void; onEdit: (l: Location) => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<Record<string, string>>({});
  const [removing, setRemoving] = useState<string | null>(null);
  const [signing, setSigning] = useState<string | null>(null);
  const targetOf = (id: string) => data.rules.backup_targets.findIndex((x) => x.location === id);
  async function test(l: Location) {
    setBusy(l.id);
    try {
      const c = await api.post<Checked>(`/api/storage/locations/${l.id}/check`);
      const n = c.reachable_from?.length ?? 0;
      setSaid((prev) => ({ ...prev, [l.id]: c.ok ? tn("{count} of your machines reaches it.", "{count} of your machines reach it.", n, { count: n }) : Object.values(c.errors ?? {})[0] ?? t("No machine of yours reaches it.") }));
      reload();
    } catch (e) {
      setSaid((prev) => ({ ...prev, [l.id]: sayings(e) }));
    }
    setBusy(null);
  }
  const lastTest = (l: Location) => {
    const c = l.checked;
    if (l.needs_sign_in) return <span className="pill warn">{t("Needs a new sign-in")}</span>;
    if (c.ok === undefined) return <span className="pill plain">{t("Not tested yet")}</span>;
    return (
      <span>
        <span className={`pill ${c.ok ? "ok" : "bad"}`}>{c.ok ? t("Reached") : t("Not reached")}</span>
        <span className="muted small"> {c.at ? when(c.at, lang) : ""}</span>
        {!c.ok && c.errors && <span className="small"> {Object.values(c.errors)[0]}</span>}
      </span>
    );
  };
  const room = (l: Location) => {
    const share = freeShare(l.checked);
    if (share === null) return <span className="muted">–</span>;
    return <span className={share < LOW_SPACE ? "warn-text" : undefined}>{t("{free} of {size} free", { free: size(l.checked.free_bytes ?? 0), size: size(l.checked.total_bytes ?? 0) })}</span>;
  };
  return (
    <div className="table-wrap" tabIndex={0}>
      <table className="cards-sm">
        <thead><tr><th>{t("Name")}</th><th>{t("Kind of storage")}</th><th>{t("Where")}</th><th>{t("Last test")}</th><th>{t("Room")}</th><th><span className="sr-only">{t("Actions")}</span></th></tr></thead>
        <tbody>
          {data.locations.map((l) => (
            <tr key={l.id} data-testid={`location-${l.id}`}>
              <td data-label={t("Name")}>
                <b>{l.name}</b>
                {targetOf(l.id) >= 0 && <div className="muted small">{t("Backup target {place}", { place: targetOf(l.id) + 1 })}</div>}
                {l.append_only && <div className="muted small">{t("Does not delete")}</div>}
              </td>
              <td data-label={t("Kind of storage")}>{KINDS.find(([k]) => k === l.kind)?.[1] ?? l.kind}</td>
              <td data-label={t("Where")} className="mono small">{l.where}</td>
              <td data-label={t("Last test")}>{lastTest(l)}{said[l.id] && <div className="small">{said[l.id]}</div>}</td>
              <td data-label={t("Room")}>{room(l)}</td>
              <td>
                <div className="row">
                  <button className="btn small" disabled={busy === l.id} onClick={() => test(l)}>{busy === l.id ? t("Trying the storage …") : t("Test now")}</button>
                  <button className="btn small" onClick={() => onEdit(l)}>{t("Change")}</button>
                  {l.kind === "internxt" && <button className="btn small" onClick={() => setSigning(signing === l.id ? null : l.id)}>{t("Sign in again")}</button>}
                  <button className="btn small ghost" onClick={() => setRemoving(removing === l.id ? null : l.id)}>{t("Remove")}</button>
                </div>
                {signing === l.id && <SignIn location={l} onDone={() => { setSigning(null); reload(); }} />}
                {removing === l.id && <Remove location={l} onDone={() => { setRemoving(null); reload(); }} />}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The password of the account asked for with each change; the identity provider confirms otherwise. */
function useConfirmation() {
  const { session } = useSession();
  const [mine, setMine] = useState("");
  return { mine, setMine, ready: !!mine || session.source === "oidc" };
}

function Remove({ location, onDone }: { location: Location; onDone: () => void }) {
  const t = useT();
  const { mine, setMine, ready } = useConfirmation();
  const [error, setError] = useState<string | null>(null);
  async function remove(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api.del(`/api/storage/locations/${location.id}`, { your_password: mine });
      onDone();
    } catch (err) {
      setError(sayings(err));
    }
  }
  return (
    <form className="stack small" onSubmit={remove}>
      <span>{t("What is stored in {name} stays there. OpsTend only forgets how to reach it.", { name: location.name })}</span>
      {error && <div className="banner warn small">{error}</div>}
      <ConfirmYourself name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div><button className="btn small primary" disabled={!ready}>{t("Remove {name}", { name: location.name })}</button></div>
    </form>
  );
}

/** Sign in to Internxt again, after a password change or when it asked for a code. */
function SignIn({ location, onDone }: { location: Location; onDone: () => void }) {
  const t = useT();
  const { mine, setMine, ready } = useConfirmation();
  const [login, setLogin] = useState("");
  const [code, setCode] = useState("");
  const [asked, setAsked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function go(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post(`/api/storage/locations/${location.id}/sign-in`, { your_password: mine, login, code });
      onDone();
    } catch (err) {
      if (needsCode(err)) setAsked(true);
      setError(sayings(err));
    }
    setBusy(false);
  }
  return (
    <form className="stack small" onSubmit={go}>
      {error && <div className="banner warn small">{error}</div>}
      <label className="lbl">{t("Internxt password")}<input className="field" type="password" autoComplete="off" name="storage-login" value={login} onChange={(e) => setLogin(e.target.value)} /></label>
      {asked && <label className="lbl">{t("Two-factor code")}<input className="field" inputMode="numeric" autoComplete="one-time-code" name="storage-code" value={code} onChange={(e) => setCode(e.target.value)} /></label>}
      <ConfirmYourself name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div><button className="btn small primary" disabled={busy || !login || !ready}>{busy ? t("Trying the storage …") : t("Sign in")}</button></div>
    </form>
  );
}

/** Add or change a location; saving tests it from the machines and refuses one that fails. */
function LocationForm({ current, onCancel, onSaved }: { current: Location | null; onCancel: () => void; onSaved: (password: string | null) => void }) {
  const t = useT();
  const [name, setName] = useState(current?.name ?? "");
  const [target, setTarget] = useState<Target>(current ? { ...EMPTY, ...current.target, kind: current.kind } : EMPTY);
  const [secret, setSecret] = useState<StorageSecrets>(NO_SECRETS);
  const [appendOnly, setAppendOnly] = useState(current?.append_only ?? false);
  const [backupTarget, setBackupTarget] = useState(true);
  const [code, setCode] = useState(false);
  const [ownPassword, setOwnPassword] = useState(!!current?.own_repository_key);
  const { mine, setMine, ready } = useConfirmation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const settings: Record<string, unknown> = {};
    for (const k of KEYS[target.kind]) if (target[k] !== "" && target[k] !== undefined) settings[k] = target[k];
    const given = Object.fromEntries(Object.entries(secret).filter(([, v]) => v));
    try {
      const body = { your_password: mine, name: name.trim(), kind: target.kind, target: settings, append_only: appendOnly, backup_target: backupTarget, secrets: given };
      const done = current
        ? await api.put<{ password: string | null }>(`/api/storage/locations/${current.id}`, body)
        : await api.post<{ password: string | null }>("/api/storage/locations", body);
      onSaved(done.password);
    } catch (err) {
      const said = sayings(err);
      if (needsCode(err)) setCode(true);
      if (needs(err) === "password") setOwnPassword(true);
      setError(said);
    }
    setBusy(false);
  }
  return (
    <form className="stack" onSubmit={save}>
      {error && <div className="banner warn small" role="alert">{error}</div>}
      <label className="lbl">{t("Name")}<input className="field" name="storage-name" placeholder={t("NAS at the first site")} value={name} onChange={(e) => setName(e.target.value)} /></label>
      <StorageFields target={target} onTarget={setTarget}
        secret={secret} onSecret={setSecret} unchanged={!!current} needCode={code} fixedKind={!!current} />
      {target.kind === "s3" && <p className="small muted">{t("Safest: a key that may not delete, and object lock on the bucket. Then even somebody who takes over a node cannot destroy older copies.")}</p>}
      <label className="row small"><input type="checkbox" name="storage-append_only" checked={appendOnly} onChange={(e) => setAppendOnly(e.target.checked)} />{t("This storage refuses deleting. OpsTend then never thins out its copies; how long they stay is up to the server.")}</label>
      {!current && <label className="row small"><input type="checkbox" name="storage-backup_target" checked={backupTarget} onChange={(e) => setBackupTarget(e.target.checked)} />{t("Copy the backups of all applications here")}</label>}
      {ownPassword ? (
        <label className="lbl">{t("Password of the repository that is already there")}
          <input className="field" type="password" autoComplete="off" name="storage-password" placeholder={current ? t("unchanged") : ""} value={secret.password} onChange={(e) => setSecret({ ...secret, password: e.target.value })} /></label>
      ) : null}
      <ConfirmYourself name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div className="row">
        <button className="btn primary" disabled={busy || !ready || !name.trim()}>{busy ? t("Trying the storage …") : t("Check and save")}</button>
        <button type="button" className="btn ghost" onClick={onCancel}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

/** Where the storage is and how to log in: the same fields wherever a storage is named. */
export function StorageFields({ target, onTarget, secret, onSecret, unchanged = false, needCode = false, fixedKind = false }: {
  target: Target; onTarget: (target: Target) => void; secret: StorageSecrets; onSecret: (secret: StorageSecrets) => void; unchanged?: boolean; needCode?: boolean; fixedKind?: boolean;
}) {
  const t = useT();
  const field = (name: keyof Target, label: string, placeholder = "") => (
    <label className="lbl">{label}<input className="field" name={`storage-${name}`} placeholder={placeholder} value={String(target[name])}
      onChange={(e) => onTarget({ ...target, [name]: name === "port" ? Number(e.target.value) : e.target.value })} /></label>
  );
  const hidden = (name: keyof StorageSecrets, label: string) => (
    <label className="lbl">{label}<input className="field" type="password" autoComplete="off" name={`storage-${name}`} placeholder={unchanged ? t("unchanged") : ""} value={secret[name]} onChange={(e) => onSecret({ ...secret, [name]: e.target.value })} /></label>
  );
  const text = (name: "ssh_key" | "remote" | "cacert", label: string, placeholder: string, secretValue: boolean) => (
    <label className="lbl">{label}<textarea className="field mono" rows={5} name={`storage-${name}`} placeholder={secretValue && unchanged ? t("unchanged") : placeholder}
      value={secretValue ? secret[name as "ssh_key" | "remote"] : target.cacert}
      onChange={(e) => (secretValue ? onSecret({ ...secret, [name]: e.target.value }) : onTarget({ ...target, cacert: e.target.value }))} /></label>
  );
  const helper: Record<Kind, string> = {
    s3: t("Any S3 server: Amazon, Wasabi, MinIO, Backblaze and others."),
    sftp: t("A server you reach over SSH."),
    webdav: t("A WebDAV server, such as Nextcloud or ownCloud. Use an app password where the server offers one."),
    internxt: `${t("Needs an Internxt plan that allows rclone. If your account uses two-factor sign-in, OpsTend asks for a code once.")} ${t("Another way: Internxt's own WebDAV server, added from the catalog and then entered here as WebDAV. All copies then pass the machine that runs it, and its image puts the Internxt password on a command line inside its own container. This direct way stays the recommended one.")}`,
    rclone: t("Paste one remote as `rclone config show` prints it. Options that start programs or read files of the machine are refused."),
    rest: t("Safest with --append-only on the server: then nobody who takes over a machine can delete older copies."),
  };
  return (
    <>
      {fixedKind ? <p><b>{KINDS.find(([k]) => k === target.kind)?.[1]}</b></p> : (
        <div className="seg" role="group" aria-label={t("Kind of storage")}>
          {KINDS.map(([k, label]) => <button type="button" key={k} aria-pressed={target.kind === k} onClick={() => onTarget({ ...target, kind: k })}>{label}</button>)}
        </div>
      )}
      <p className="small muted">{helper[target.kind]}</p>
      {target.kind === "s3" && (
        <>
          {field("endpoint", t("Server address"), "https://s3.example.com")}
          {field("bucket", t("Bucket"))}
          {field("prefix", t("Folder"))}
          {field("region", t("Region (only if your provider asks for one)"))}
          {hidden("access_key", t("Access key"))}
          {hidden("secret_key", t("Secret key"))}
        </>
      )}
      {target.kind === "sftp" && (
        <>
          {field("host", t("Server"))}
          {field("port", t("Port"))}
          {field("user", t("User name"))}
          {field("path", t("Folder"), "/srv/opstend")}
          {field("host_key", t("The server's host key"), "ssh-ed25519 AAAA…")}
          <p className="small muted">{t("On the server, `cat /etc/ssh/ssh_host_ed25519_key.pub` shows it. OpsTend connects only to a server with exactly this key.")}</p>
          {text("ssh_key", t("Private SSH key"), "-----BEGIN OPENSSH PRIVATE KEY-----", true)}
        </>
      )}
      {target.kind === "webdav" && (
        <>
          {field("url", t("Server address"), "https://cloud.example.com/remote.php/dav/files/me")}
          {target.url.trim().toLowerCase().startsWith("http://") && <div className="banner warn small">{t("Without https the password travels readable.")}</div>}
          <label className="lbl">{t("Kind of server")}
            <select className="field" name="storage-vendor" value={target.vendor} onChange={(e) => onTarget({ ...target, vendor: e.target.value })}>
              {VENDORS.map((v) => <option key={v} value={v}>{{ nextcloud: "Nextcloud", owncloud: "ownCloud", infinitescale: "ownCloud Infinite Scale", "sharepoint-ntlm": "SharePoint (NTLM)", rclone: "rclone serve webdav", other: t("Other") }[v]}</option>)}
            </select></label>
          {field("user", t("User name"))}
          {field("path", t("Folder"), "opstend")}
          {hidden("login", t("Password"))}
        </>
      )}
      {target.kind === "internxt" && (
        <>
          {field("email", t("Internxt account (e-mail address)"))}
          {field("path", t("Folder"), "opstend")}
          {hidden("login", t("Password"))}
          {needCode && <label className="lbl">{t("Two-factor code")}<input className="field" inputMode="numeric" autoComplete="one-time-code" name="storage-code" value={secret.code} onChange={(e) => onSecret({ ...secret, code: e.target.value })} /></label>}
        </>
      )}
      {target.kind === "rclone" && (
        <>
          {field("path", t("Folder"), "opstend")}
          {text("remote", t("The remote"), "[mine]\ntype = …", true)}
        </>
      )}
      {target.kind === "rest" && (
        <>
          {field("url", t("Server address"), "https://nas.example.com:8000")}
          {field("path", t("Folder"), "opstend")}
          {field("user", t("User name"))}
          {hidden("login", t("Password"))}
          {text("cacert", t("Certificate of the server (PEM, only if it is not from a known authority)"), "-----BEGIN CERTIFICATE-----", false)}
        </>
      )}
    </>
  );
}

/** Which locations every backup goes to, in order, and how many copies each keeps. */
function Rules({ data, names, reload }: { data: State; names: Record<string, string>; reload: () => void }) {
  const t = useT();
  const [list, setList] = useState<BackupTarget[] | null>(null);
  const { mine, setMine, ready } = useConfirmation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const shown = list ?? data.rules.backup_targets;
  const append = new Set(data.locations.filter((l) => l.append_only).map((l) => l.id));
  const unused = data.locations.filter((l) => !shown.some((x) => x.location === l.id));
  const edit = (next: BackupTarget[]) => setList(next);
  const move = (i: number, by: number) => {
    const next = [...shown];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    edit(next);
  };
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.put("/api/storage/rules", { your_password: mine, backup_targets: shown });
      setList(null);
      setMine("");
      reload();
    } catch (err) {
      setError(sayings(err));
    }
    setBusy(false);
  }
  return (
    <Card title={t("Backup targets")} sub={t("Every backup is copied to each of these, in this order. A target that is down does not hold up the others.")}>
      <form className="stack" onSubmit={save}>
        {error && <div className="banner warn small">{error}</div>}
        {shown.length === 0 && <div className="banner warn small">{t("No backup goes outside the fleet. Add a storage as a backup target.")}</div>}
        {shown.map((x, i) => (
          <div key={x.location} className="item small" data-testid={`target-${x.location}`}>
            <div className="row between">
              <b>{i + 1}. {names[x.location] ?? x.location}</b>
              <span className="row">
                <button type="button" className="btn small" disabled={i === 0} aria-label={t("Move {name} up", { name: names[x.location] ?? x.location })} onClick={() => move(i, -1)}><Icon name="chevron-up" size={14} /></button>
                <button type="button" className="btn small" disabled={i === shown.length - 1} aria-label={t("Move {name} down", { name: names[x.location] ?? x.location })} onClick={() => move(i, 1)}><Icon name="chevron-down" size={14} /></button>
                <button type="button" className="btn small ghost" onClick={() => edit(shown.filter((_, j) => j !== i))}>{t("Take out of the rules")}</button>
              </span>
            </div>
            {append.has(x.location) ? <span className="muted">{t("This storage refuses deleting. OpsTend never thins out its copies there.")}</span> : (
              <div className="row">
                {(["daily", "weekly", "monthly"] as const).map((k) => (
                  <label key={k} className="lbl">{{ daily: t("Daily copies"), weekly: t("Weekly copies"), monthly: t("Monthly copies") }[k]}
                    <input className="field" type="number" min={0} max={k === "daily" ? 366 : k === "weekly" ? 520 : 240} name={`storage-keep-${x.location}-${k}`} value={x.keep[k]}
                      onChange={(e) => edit(shown.map((y, j) => (j === i ? { ...y, keep: { ...y.keep, [k]: Number(e.target.value) } } : y)))} /></label>
                ))}
              </div>
            )}
          </div>
        ))}
        {unused.length > 0 && (
          <label className="lbl">{t("Add a backup target")}
            <select className="field" name="storage-add-target" value="" onChange={(e) => e.target.value && edit([...shown, { location: e.target.value, keep: { daily: 7, weekly: 4, monthly: 6 } }])}>
              <option value="">{t("Choose a storage")}</option>
              {unused.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
            </select></label>
        )}
        {list && (
          <>
            <ConfirmYourself name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
            <div className="row">
              <button className="btn primary" disabled={busy || !ready}>{t("Save the backup targets")}</button>
              <button type="button" className="btn ghost" onClick={() => { setList(null); setError(null); }}>{t("Cancel")}</button>
            </div>
          </>
        )}
      </form>
    </Card>
  );
}

/** The newest backup of each application and where it has been copied, with warnings. */
function Applications({ data }: { data: State }) {
  const t = useT();
  const lang = useLang();
  const targets = new Set(data.rules.backup_targets.map((x) => x.location));
  const shown = data.locations.filter((l) => targets.has(l.id) || data.applications.some((a) => a.copies[l.id]));
  const warnings: string[] = [];
  for (const l of shown) {
    const failing = data.applications.some((a) => {
      const c = a.copies[l.id];
      return c?.state === "failed" && c.at && olderThanADay(c.at);
    });
    if (failing || (l.checked.ok === false && l.checked.at && olderThanADay(l.checked.at))) warnings.push(t("Copies to {place} have not worked for a day", { place: l.name }));
    const share = freeShare(l.checked);
    if (share !== null && share < LOW_SPACE) warnings.push(t("Less than a tenth of {name} is free.", { name: l.name }));
  }
  return (
    <Card title={t("Newest backup of each application")} flush>
      {warnings.length > 0 && <div className="banner warn small" role="alert">{warnings.map((w) => <div key={w}>{w}</div>)}</div>}
      {data.applications.length === 0 && <Empty>{t("No application keeps data.")}</Empty>}
      {data.applications.map((a) => (
        <div key={a.workload} className="item small" data-testid={`app-${a.workload}`}>
          <div className="row between"><b>{a.name}</b></div>
          <span className="muted">{a.backup ? t("Backup from {when}", { when: when(a.backup, lang) }) : t("No backup yet.")}</span>
          <div className="chips">
            {shown.map((l) => {
              const c = a.copies[l.id];
              return (
                <span key={l.id} className={`pill ${c?.state === "copied" ? "ok" : c?.state === "failed" ? "bad" : ""}`} title={c?.verify_failed?.error || c?.error || undefined}>
                  {l.name} · {c?.state === "copied" ? `${t("Outside")}${c.at ? ` ${when(c.at, lang)}` : ""}` : c?.state === "failed" ? t("failed") : t("Waiting")}
                  {c?.verify_failed ? ` · ${t("Last check failed")}` : c?.verified ? ` · ${t("Read back and checked {when}", { when: when(c.verified, lang) })}` : ""}
                </span>
              );
            })}
          </div>
          {shown.map((l) => a.copies[l.id]?.state === "failed" && a.copies[l.id].error ? <span key={l.id}>{l.name}: {a.copies[l.id].error}</span> : null)}
        </div>
      ))}
    </Card>
  );
}

/** What a backup target holds, asked there when wanted; the target is chosen when there are several. */
function Copies({ targets }: { targets: { id: string; name: string }[] }) {
  const t = useT();
  const lang = useLang();
  const flow = useJobFlow();
  const [copies, setCopies] = useState<Copied[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (targets.length === 0) return null;
  const at = targets.find((x) => x.id === chosen) ?? targets[0];
  const look = async () => {
    setBusy(true);
    setError(null);
    try {
      setCopies(await api.get<Copied[]>(`/api/offsite/copies?location=${encodeURIComponent(at.id)}`));
    } catch (e) {
      setError(String((e as Error).message));
    }
    setBusy(false);
  };
  return (
    <Card title={t("What is there")} sub={t("To get data back when the machine that kept a backup is gone: bring a copy back, then restore it on the application's page.")}
      action={<span className="row" style={{ minWidth: 0, maxWidth: "100%" }}>
        {targets.length > 1 && (
          <select className="field" style={{ width: "auto", maxWidth: "min(100%, 20rem)", minWidth: 0 }} name="storage-copies-location" aria-label={t("Storage to look in")} value={at.id} onChange={(e) => { setChosen(e.target.value); setCopies(null); }}>
            {targets.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
        )}
        <button className="btn small" disabled={busy} onClick={look}><Icon name="search" size={14} />{busy ? t("Looking …") : t("Look")}</button>
      </span>} flush>
      {error && <div className="banner warn small">{error}</div>}
      {copies?.length === 0 && <Empty>{t("No copy yet.")}</Empty>}
      {copies?.map((c) => (
        <div key={c.snapshot} className="item small">
          <div className="row between">
            <span><b>{c.name ?? c.workload}</b> <span className="muted">· {new Date(c.time).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</span></span>
            <span className="row">
              {c.listed && <button className="btn small" onClick={() => flow.start(() => api.post<Job>("/api/offsite/verify", { workload: c.workload, location: at.id, snapshot: c.snapshot }))}>{t("Check now")}</button>}
              <button className="btn small" onClick={() => flow.start(() => api.post<Job>("/api/offsite/fetch", { workload: c.workload, snapshot: c.snapshot, location: at.id }))}>{t("Bring back")}</button>
            </span>
          </div>
          <span className="muted mono">{c.snapshot.slice(0, 12)}{c.listed ? "" : ` · ${t("no longer listed here")}`}</span>
        </div>
      ))}
      {flow.dialog}
    </Card>
  );
}
