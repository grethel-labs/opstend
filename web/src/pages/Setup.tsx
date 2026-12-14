import { asset } from "../mode";
import { useEffect, useRef, useState } from "react";
import { api, type ApiError, type Session } from "../api";
import { Icon } from "../components/Icon";
import { size, useLang, useT } from "../lib";
import { EMPTY, NO_SECRETS, StorageFields, whereIs, type StorageSecrets, type Target } from "./Storage";

type Path = "new" | "join" | "restore";
type Found = { snapshot: string; time: string; name: string; bytes: number };

/** The setup code from the installer's link; it is removed from the address bar at once. */
function codeFromLink(): string {
  const match = window.location.hash.match(/[?&]code=([A-Za-z0-9-]+)/);
  if (!match) return "";
  window.history.replaceState(null, "", `${window.location.pathname}#/`);
  return match[1];
}

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <main className="setup">
      <div className="card setup-card">
        <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} /><h1>OpsTend</h1></div>
        {children}
      </div>
    </main>
  );
}

/** First start: begin a new OpsTend, or make this machine part of an existing one. */
export function Setup({ session, onDone }: { session: Session; onDone: () => void }) {
  const t = useT();
  const [path, setPath] = useState<Path | null>(null);
  const [code, setCode] = useState(codeFromLink);
  const hadCode = useRef(code !== "").current;
  const [joining, setJoining] = useState(session.joining === true);
  const [restoring, setRestoring] = useState(false);

  if (joining) return <Joining onDone={onDone} />;
  if (restoring) return <Joining onDone={onDone} restoring />;

  const codeField = session.needs_code && !hadCode && (
    <label className="lbl">{t("Setup code")}
      <input className="field mono" name="setup-code" value={code} onChange={(e) => setCode(e.target.value)} placeholder="XXXX-XXXX-XXXX" autoComplete="off" spellCheck={false} />
      <span className="help">{t("Shown at the end of the installation. On this machine, `sudo opstend setup-code` shows it again.")}</span>
    </label>
  );

  return (
    <Frame>
      {!path && (
        <>
          <p className="muted">{session.node ? t("{name} ({address}) is ready. What should it be?", session.node) : t("This machine is ready. What should it be?")}</p>
          <button className="preset" onClick={() => setPath("new")} data-zorec="setup-new">
            <span className="row"><Icon name="spark" /><b>{t("A new OpsTend")}</b></span>
            <span className="small">{t("This is the first machine. You create your account and add the others from here.")}</span>
          </button>
          <button className="preset" onClick={() => setPath("join")} data-zorec="setup-join">
            <span className="row"><Icon name="link" /><b>{t("Connect to my existing OpsTend")}</b></span>
            <span className="small">{t("This machine becomes another node of it. You keep your account, hosts and settings.")}</span>
          </button>
          <button className="preset" onClick={() => setPath("restore")} data-zorec="setup-restore">
            <span className="row"><Icon name="download" /><b>{t("Restore my OpsTend")}</b></span>
            <span className="small">{t("All controllers are lost. This machine takes over from OpsTend's copy in your storage outside the fleet. You need the repository password and the recovery code.")}</span>
          </button>
        </>
      )}
      {path === "new" && <NewOpsTend code={code} codeField={codeField} onBack={() => setPath(null)} onDone={onDone} />}
      {path === "restore" && <RestoreFromOutside code={code} codeField={codeField} needsCode={session.needs_code === true} onBack={() => setPath(null)} onStarted={() => setRestoring(true)} />}
      {path === "join" && <JoinExisting code={code} codeField={codeField} needsCode={session.needs_code === true} onBack={() => setPath(null)} onStarted={() => setJoining(true)} />}
    </Frame>
  );
}

function NewOpsTend({ code, codeField, onBack, onDone }: { code: string; codeField: React.ReactNode; onBack: () => void; onDone: () => void }) {
  const t = useT();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [ownVault, setOwnVault] = useState(false);
  const [directory, setDirectory] = useState("directory");
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    if (password !== again) return setError(t("The two passwords differ."));
    setError(null);
    try {
      await api.post("/api/setup", { username, password, code, secrets: ownVault ? "own" : "openbao", directory });
      onDone();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <p className="muted">{t("Create the first administrator account.")}</p>
      {codeField}
      <label className="lbl">{t("User name")}<input className="field" name="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus /></label>
      <label className="lbl">{t("Password")}<span className="help">{t("At least 12 characters")}</span>
        <input className="field" type="password" name="new-password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
      <label className="lbl">{t("Repeat the password")}<input className="field" type="password" name="repeat-password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} /></label>
      <div className="stack small" data-testid="setup-secrets">
        <b>{t("Secrets")}</b>
        <span className="muted">{ownVault
          ? t("You enter your own OpenBao or Vault under Settings, Secrets after signing in. Nothing is installed; until then, applications that need a secret wait.")
          : t("OpsTend runs its secrets service, OpenBao, for the passwords and keys of your applications and services. It installs, seals, backs up and repairs it by itself; there is nothing for you to do.")}</span>
        <label className="chk"><input type="checkbox" name="own-vault" checked={ownVault} onChange={(e) => setOwnVault(e.target.checked)} />{t("Use my own OpenBao or Vault instead")}</label>
      </div>
      <label className="lbl">{t("Linux directory, DNS and certificates")}
        <select className="field" name="directory" value={directory} onChange={(e) => setDirectory(e.target.value)}>
          <option value="directory">{t("Grethel Labs Directory (FreeIPA)")}</option>
          <option value="own">{t("Use my own FreeIPA server")}</option>
          <option value="disabled">{t("Continue without FreeIPA")}</option>
        </select>
        <span className="help">{t("OpsTend connects over a private network after the server and its CA are configured.")}</span>
      </label>
      {error && <div className="banner warn">{error}</div>}
      <div className="row"><button type="button" className="btn ghost" onClick={onBack}>{t("Back")}</button><button className="btn primary" disabled={!username || password.length < 12 || !again}>{t("Create account")}</button></div>
    </form>
  );
}

function JoinExisting({ code, codeField, needsCode, onBack, onStarted }: { code: string; codeField: React.ReactNode; needsCode: boolean; onBack: () => void; onStarted: () => void }) {
  const t = useT();
  const [connection, setConnection] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/setup/join", { code, connection_code: connection.trim(), name: name.trim() });
      onStarted();
    } catch (e) {
      setError(String((e as Error).message));
      setBusy(false);
    }
  }
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <ol className="small muted setup-how">
        <li>{t("Open your existing OpsTend.")}</li>
        <li>{t("Go to Cluster and roles → Connect a node.")}</li>
        <li>{t("Copy the connection code and paste it here. It works once, for 30 minutes.")}</li>
      </ol>
      {codeField}
      <label className="lbl">{t("Connection code")}<textarea className="field mono" name="connection-code" rows={4} value={connection} onChange={(e) => setConnection(e.target.value)} spellCheck={false} autoFocus /></label>
      <details>
        <summary className="small">{t("Use another name for this machine")}</summary>
        <label className="lbl" style={{ marginTop: 8 }}>{t("Name")}<input className="field" name="node-name" value={name} onChange={(e) => setName(e.target.value)} pattern="[A-Za-z0-9][A-Za-z0-9-]*" /></label>
      </details>
      {error && <div className="banner warn">{error}</div>}
      <div className="row"><button type="button" className="btn ghost" onClick={onBack}>{t("Back")}</button>
        <button className="btn primary" disabled={busy || !connection.trim() || (needsCode && !code)}>{busy ? <span className="spinner" /> : <Icon name="link" size={14} />}{t("Connect")}</button></div>
    </form>
  );
}

/** Internxt asks for a two-factor code: the API answers 409 with `need: code`. */
function wantsCode(e: unknown) {
  const detail = (e as ApiError).body?.detail as { need?: string } | string | undefined;
  return typeof detail === "object" && detail?.need === "code";
}
function said(e: unknown) {
  const detail = (e as ApiError).body?.detail as { detail?: string } | string | undefined;
  return typeof detail === "object" && detail?.detail ? detail.detail : String((e as Error).message);
}

/** From OpsTend's copy outside the fleet: look for copies, then restore one with the recovery code. */
function RestoreFromOutside({ code, codeField, needsCode, onBack, onStarted }: { code: string; codeField: React.ReactNode; needsCode: boolean; onBack: () => void; onStarted: () => void }) {
  const t = useT();
  const lang = useLang();
  const [target, setTarget] = useState<Target>(EMPTY);
  const [secret, setSecret] = useState<StorageSecrets>(NO_SECRETS);
  const [asksCode, setAsksCode] = useState(false);
  const [found, setFound] = useState<Found[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [recovery, setRecovery] = useState("");
  const [takeOver, setTakeOver] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // `code` of the page is the setup code; the two-factor code of Internxt travels as `login_code`.
  const { code: loginCode, ...rest } = secret;
  const storage = { code, target, ...rest, login_code: loginCode };
  async function look() {
    setBusy(true);
    setError(null);
    try {
      const copies = await api.post<Found[]>("/api/setup/outside/copies", storage);
      setFound(copies);
      setChosen(copies[0]?.snapshot ?? "");
    } catch (e) {
      if (wantsCode(e)) setAsksCode(true);
      setError(said(e));
    }
    setBusy(false);
  }
  async function restore() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/setup/outside", { ...storage, snapshot: chosen, recovery_code: recovery.trim(), take_over: takeOver.trim() });
      onStarted();
    } catch (e) {
      if (wantsCode(e)) setAsksCode(true);
      setError(said(e));
      setBusy(false);
    }
  }
  if (found) {
    return (
      <form className="stack" data-testid="restore-copies" onSubmit={(e) => { e.preventDefault(); restore(); }}>
        <p className="muted">{t("Copies of OpsTend in {where}. The newest is chosen.", { where: whereIs(target) })}</p>
        <div className="stack" role="radiogroup" aria-label={t("Copies")}>
          {found.map((c, i) => (
            <label key={c.snapshot} className="row small">
              <input type="radio" name="copy" value={c.snapshot} checked={chosen === c.snapshot} onChange={() => setChosen(c.snapshot)} />
              <span><b>{new Date(c.time).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</b> <span className="muted">· {size(c.bytes)}{i === 0 ? ` · ${t("newest")}` : ""}</span></span>
            </label>
          ))}
        </div>
        <label className="lbl">{t("Recovery code")}
          <input className="field mono" name="recovery-code" placeholder="XXXX-XXXX-…" autoComplete="off" spellCheck={false} value={recovery} onChange={(e) => setRecovery(e.target.value)} autoFocus />
          <span className="help">{t("Shown once when it was created. Everything saved after the copy is not in it.")}</span>
        </label>
        <details>
          <summary className="small">{t("Take the place of another lost controller")}</summary>
          <label className="lbl" style={{ marginTop: 8 }}>{t("Name")}<input className="field" name="take-over" value={takeOver} onChange={(e) => setTakeOver(e.target.value)} pattern="[A-Za-z0-9][A-Za-z0-9-]*" /></label>
          <span className="help small">{t("Empty: the first controller in the copy. Machines that survived recognise this machine by that name.")}</span>
        </details>
        {error && <div className="banner warn">{error}</div>}
        <div className="row"><button type="button" className="btn ghost" onClick={() => { setFound(null); setError(null); }}>{t("Back")}</button>
          <button className="btn primary" disabled={busy || !chosen || !recovery.trim()}>{busy ? <span className="spinner" /> : <Icon name="download" size={14} />}{t("Restore")}</button></div>
      </form>
    );
  }
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); look(); }}>
      <p className="muted">{t("Enter the storage as it was in Settings → Storage. It is used for this restore only; the settings come back with your OpsTend.")}</p>
      {codeField}
      <StorageFields target={target} onTarget={setTarget} secret={secret} onSecret={setSecret} needCode={asksCode} />
      <label className="lbl">{t("Repository password")}<input className="field" type="password" autoComplete="off" name="storage-password" value={secret.password} onChange={(e) => setSecret({ ...secret, password: e.target.value })} />
        <span className="help">{t("OpsTend showed it once when the storage was set up.")}</span></label>
      {error && <div className="banner warn">{error}</div>}
      <div className="row"><button type="button" className="btn ghost" onClick={onBack}>{t("Back")}</button>
        <button className="btn primary" disabled={busy || !secret.password || (needsCode && !code)}>{busy ? <span className="spinner" /> : <Icon name="search" size={14} />}{busy ? t("Looking …") : t("Look for copies")}</button></div>
    </form>
  );
}

/** The node restarts as a member and receives the cluster's state, or with a restored state. */
function Joining({ onDone, restoring = false }: { onDone: () => void; restoring?: boolean }) {
  const t = useT();
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const started = Date.now();
    const timer = window.setInterval(() => {
      if (Date.now() - started > 90_000) setSlow(true);
      api.get<Session>("/api/session").then((s) => {
        if (!s.setup && !s.joining) onDone();
      }, () => undefined); // expected while the service restarts
    }, 2000);
    return () => window.clearInterval(timer);
  }, [onDone]);
  return (
    <Frame>
      <div className="stack" data-testid="joining">
        <p><span className="spinner" /> <b>{restoring ? t("Restoring …") : t("Connecting …")}</b></p>
        <p className="muted small">{restoring ? t("This machine restarts with your OpsTend's data. Then you sign in with your existing account.") : t("This machine restarts and receives the data of your OpsTend. Then you sign in with your existing account.")}</p>
        {slow && restoring && <div className="banner warn">{t("This takes longer than usual. On this machine, `sudo journalctl -u opstend` shows why.")}</div>}
        {slow && !restoring && <div className="banner warn">{t("This takes longer than usual. Check that this machine can reach port 47471 of your other nodes, and that they can reach this one.")}</div>}
      </div>
    </Frame>
  );
}
