import { asset } from "../mode";
import { useEffect, useRef, useState } from "react";
import { api, type Session } from "../api";
import { Icon } from "../components/Icon";
import { useT } from "../lib";

type Path = "new" | "join";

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

  if (joining) return <Joining onDone={onDone} />;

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
        </>
      )}
      {path === "new" && <NewOpsTend code={code} codeField={codeField} onBack={() => setPath(null)} onDone={onDone} />}
      {path === "join" && <JoinExisting code={code} codeField={codeField} needsCode={session.needs_code === true} onBack={() => setPath(null)} onStarted={() => setJoining(true)} />}
    </Frame>
  );
}

function NewOpsTend({ code, codeField, onBack, onDone }: { code: string; codeField: React.ReactNode; onBack: () => void; onDone: () => void }) {
  const t = useT();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    if (password !== again) return setError(t("The two passwords differ."));
    setError(null);
    try {
      await api.post("/api/setup", { username, password, code });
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

/** The node restarts as a member and receives the cluster's state. */
function Joining({ onDone }: { onDone: () => void }) {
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
        <p><span className="spinner" /> <b>{t("Connecting …")}</b></p>
        <p className="muted small">{t("This machine restarts and receives the data of your OpsTend. Then you sign in with your existing account.")}</p>
        {slow && <div className="banner warn">{t("This takes longer than usual. Check that this machine can reach port 47471 of your other nodes, and that they can reach this one.")}</div>}
      </div>
    </Frame>
  );
}
