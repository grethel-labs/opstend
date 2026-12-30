import { asset } from "../mode";
import { useEffect, useRef, useState } from "react";
import { api, type ApiError, type Session } from "../api";
import { Icon } from "../components/Icon";
import { Button, Choice, Field, Section, Switch, type ActionResult } from "../elements";
import { size, useLang, useT } from "../lib";
import { Stations } from "../look/drawings";
import { Figure } from "../look/zorec/Figure";
import "./people.css";
import { EMPTY, NO_SECRETS, StorageFields, whereIs, type StorageSecrets, type Target } from "./Storage";

type Path = "new" | "join" | "restore";
type Found = { snapshot: string; time: string; name: string; bytes: number };

/** The setup code from the installer's link; it is removed from the address bar at once. */
function codeFromLink(): string {
  const match = window.location.hash.match(/[?&]code=([A-Za-z0-9-]+)/);
  if (!match) return "";
  window.history.replaceState(window.history.state, "", `${window.location.pathname}#/`);
  return match[1];
}

function Frame({ children }: { children: React.ReactNode }) {
  const t = useT();
  return (
    <main className="door">
      <div className="door-card">
        <Section id="setup" name={t("Set up")} title="">
          <div className="stack">
            <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} height={40} /><h1>OpsTend</h1></div>
            {children}
          </div>
        </Section>
      </div>
    </main>
  );
}

/** Where the setup stands: the stations of the chosen way, and Zorec beside the sentence on the
 * next step. Drawing only: nothing here goes to a language model. */
function Way({ names, at, say }: { names: string[]; at: number; say: React.ReactNode }) {
  const t = useT();
  const step = Math.min(at, names.length - 1);
  return (
    <div className="way" data-testid="setup-way">
      {names.length > 0 && <>
        <Stations done={at} total={names.length} label={names[step]} />
        <p className="small"><b>{t("Step {step} of {total}: {name}", { step: step + 1, total: names.length, name: names[step] })}</b></p>
      </>}
      <div className="way-say">
        <Figure pose={names.length === 0 ? "waves" : "listens"} size={56} />
        <p className="muted">{say}</p>
      </div>
    </div>
  );
}

/** The names of the stations of each way, the choice itself being the first. */
function useWays(): Record<Path, string[]> {
  const t = useT();
  return {
    new: [t("Choose"), t("Account")],
    join: [t("Choose"), t("Connection code"), t("Connect")],
    restore: [t("Choose"), t("Storage"), t("Copy")],
  };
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
    <Field id="setup/code" name={t("Setup code")} field="setup-code" secret mono value={code} onChange={setCode} placeholder="XXXX-XXXX-XXXX" autoComplete="off" spellCheck={false}
      help={t("Shown at the end of the installation. On this machine, `sudo opstend setup-code` shows it again.")} />
  );

  return (
    <Frame>
      {!path && (
        <>
          <Way names={[]} at={0} say={session.node ? t("{name} ({address}) is ready. What should it be?", session.node) : t("This machine is ready. What should it be?")} />
          <Choose id="new" icon="spark" name={t("A new OpsTend")} say={t("This is the first machine. You create your account and add the others from here.")} onPress={() => setPath("new")} />
          <Choose id="join" icon="link" name={t("Connect to my existing OpsTend")} say={t("This machine becomes another node of it. You keep your account, hosts and settings.")} onPress={() => setPath("join")} />
          <Choose id="restore" icon="download" name={t("Restore my OpsTend")} say={t("All controllers are lost. This machine takes over from OpsTend's copy in your storage outside the fleet. You need the repository password and the recovery code.")} onPress={() => setPath("restore")} />
        </>
      )}
      {path === "new" && <NewOpsTend code={code} codeField={codeField} onBack={() => setPath(null)} onDone={onDone} />}
      {path === "restore" && <RestoreFromOutside code={code} codeField={codeField} needsCode={session.needs_code === true} onBack={() => setPath(null)} onStarted={() => setRestoring(true)} />}
      {path === "join" && <JoinExisting code={code} codeField={codeField} needsCode={session.needs_code === true} onBack={() => setPath(null)} onStarted={() => setJoining(true)} />}
    </Frame>
  );
}

function Choose({ id, icon, name, say, onPress }: { id: Path; icon: string; name: string; say: string; onPress: () => void }) {
  return (
    <Button id={`setup/way/${id}`} name={name} effect="look" onPress={onPress}>
      <span className="way-tile"><span className="row"><Icon name={icon} /><b>{name}</b></span><span className="small">{say}</span></span>
    </Button>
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
  const ways = useWays();
  async function submit(): Promise<ActionResult> {
    if (password !== again) {
      const reason = t("The two passwords differ.");
      setError(reason);
      return { ok: false, reason };
    }
    setError(null);
    try {
      await api.post("/api/setup", { username, password, code, secrets: ownVault ? "own" : "openbao", directory });
      onDone();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const short = password.length > 0 && password.length < 12;
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <Way names={ways.new} at={1} say={t("Create the first administrator account.")} />
      {codeField}
      <Field id="setup/new/username" name={t("User name")} field="username" autoComplete="username" value={username} onChange={setUsername} autoFocus />
      <Field id="setup/new/password" name={t("Password")} help={t("At least 12 characters")} type="password" field="new-password" autoComplete="new-password" value={password} onChange={setPassword} />
      <Field id="setup/new/repeat" name={t("Repeat the password")} type="password" field="repeat-password" autoComplete="new-password" value={again} onChange={setAgain} />
      <div className="stack small" data-testid="setup-secrets">
        <b>{t("Secrets")}</b>
        <span className="muted">{ownVault
          ? t("You enter your own OpenBao or Vault under Settings, Secrets after signing in. Nothing is installed; until then, applications that need a secret wait.")
          : t("OpsTend runs its secrets service, OpenBao, for the passwords and keys of your applications and services. It installs, seals, backs up and repairs it by itself; there is nothing for you to do.")}</span>
        <Switch id="setup/new/own-vault" name={t("Use my own OpenBao or Vault instead")} field="own-vault" on={ownVault} onChange={setOwnVault} />
      </div>
      <Choice id="setup/new/directory" name={t("Linux directory, DNS and certificates")} field="directory" value={directory} onChange={setDirectory}
        help={t("OpsTend connects over a private network after the server and its CA are configured.")}
        options={[
          { value: "directory", name: t("Grethel Labs Directory (FreeIPA)") },
          { value: "own", name: t("Use my own FreeIPA server") },
          { value: "disabled", name: t("Continue without FreeIPA") },
        ]} />
      {error && <div className="banner warn">{error}</div>}
      <div className="row">
        <Button id="setup/new/back" name={t("Back")} look="quiet" effect="look" onPress={onBack} />
        <Button id="setup/new/create" name={t("Create account")} look="primary" effect="change" by="person" call="POST /api/setup" submit
          disabled={!username ? t("Still missing: {fields}", { fields: t("User name") }) : short || !password ? t("At least 12 characters") : !again && t("Still missing: {fields}", { fields: t("Repeat the password") })} onPress={submit} />
      </div>
    </form>
  );
}

function JoinExisting({ code, codeField, needsCode, onBack, onStarted }: { code: string; codeField: React.ReactNode; needsCode: boolean; onBack: () => void; onStarted: () => void }) {
  const t = useT();
  const [connection, setConnection] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ways = useWays();
  async function submit(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/setup/join", { code, connection_code: connection.trim(), name: name.trim() });
      onStarted();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  const missing = [!connection.trim() && t("Connection code"), needsCode && !code && t("Setup code")].filter(Boolean).join(", ");
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <Way names={ways.join} at={1} say={t("Get a connection code from your existing OpsTend.")} />
      <ol className="small muted setup-how">
        <li>{t("Open your existing OpsTend.")}</li>
        <li>{t("Go to Cluster and roles → Connect a node.")}</li>
        <li>{t("Copy the connection code and paste it here. It works once, for 30 minutes.")}</li>
      </ol>
      {codeField}
      <Field id="setup/join/code" name={t("Connection code")} field="connection-code" secret mono lines={4} value={connection} onChange={setConnection} spellCheck={false} autoFocus />
      <details>
        <summary className="small">{t("Use another name for this machine")}</summary>
        <Field id="setup/join/name" name={t("Name")} field="node-name" value={name} onChange={setName} pattern="[A-Za-z0-9][A-Za-z0-9-]*" />
      </details>
      {error && <div className="banner warn">{error}</div>}
      <div className="row">
        <Button id="setup/join/back" name={t("Back")} look="quiet" effect="look" onPress={onBack} />
        <Button id="setup/join/connect" name={t("Connect")} icon="link" look="primary" effect="change" by="person" call="POST /api/setup/join" submit busy={busy}
          disabled={missing !== "" && t("Still missing: {fields}", { fields: missing })} onPress={submit} />
      </div>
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
  const ways = useWays();
  async function look(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      const copies = await api.post<Found[]>("/api/setup/outside/copies", storage);
      setFound(copies);
      setChosen(copies[0]?.snapshot ?? "");
      setBusy(false);
      return { ok: true };
    } catch (e) {
      return failed(e);
    }
  }
  const failed = (e: unknown) => {
    const reason = said(e);
    if (wantsCode(e)) setAsksCode(true);
    setError(reason);
    setBusy(false);
    return { ok: false as const, reason };
  };
  async function restore(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/setup/outside", { ...storage, snapshot: chosen, recovery_code: recovery.trim(), take_over: takeOver.trim() });
      onStarted();
      return { ok: true };
    } catch (e) {
      return failed(e);
    }
  }
  if (found) {
    const missing = [!chosen && t("Copy"), !recovery.trim() && t("Recovery code")].filter(Boolean).join(", ");
    return (
      <form className="stack" data-testid="restore-copies" onSubmit={(e) => { e.preventDefault(); void restore(); }}>
        <Way names={ways.restore} at={2} say={t("Copies of OpsTend in {where}. The newest is chosen.", { where: whereIs(target) })} />
        <Choice id="setup/restore/copy" name={t("Copies")} look="list" field="copy" value={chosen} onChange={setChosen}
          options={found.map((c, i) => ({
            value: c.snapshot,
            name: new Date(c.time).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" }),
            help: `${size(c.bytes)}${i === 0 ? ` · ${t("newest")}` : ""}`,
          }))} />
        <Field id="setup/restore/recovery" name={t("Recovery code")} field="recovery-code" secret mono placeholder="XXXX-XXXX-…" autoComplete="off" spellCheck={false} value={recovery} onChange={setRecovery} autoFocus
          help={t("Shown once when it was created. Everything saved after the copy is not in it.")} />
        <details>
          <summary className="small">{t("Take the place of another lost controller")}</summary>
          <Field id="setup/restore/take-over" name={t("Name")} field="take-over" value={takeOver} onChange={setTakeOver} pattern="[A-Za-z0-9][A-Za-z0-9-]*" />
          <span className="help small">{t("Empty: the first controller in the copy. Machines that survived recognise this machine by that name.")}</span>
        </details>
        {error && <div className="banner warn">{error}</div>}
        <div className="row">
          <Button id="setup/restore/back" name={t("Back")} look="quiet" effect="look" onPress={() => { setFound(null); setError(null); }} />
          <Button id="setup/restore/restore" name={t("Restore")} icon="download" look="primary" effect="change" by="person" call="POST /api/setup/outside" submit busy={busy}
            disabled={missing !== "" && t("Still missing: {fields}", { fields: missing })} onPress={restore} />
        </div>
      </form>
    );
  }
  const missing = [!secret.password && t("Repository password"), needsCode && !code && t("Setup code")].filter(Boolean).join(", ");
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void look(); }}>
      <Way names={ways.restore} at={1} say={t("Enter the storage as it was in Settings → Storage. It is used for this restore only; the settings come back with your OpsTend.")} />
      {codeField}
      <StorageFields target={target} onTarget={setTarget} secret={secret} onSecret={setSecret} needCode={asksCode} />
      <Field id="setup/restore/password" name={t("Repository password")} help={t("OpsTend showed it once when the storage was set up.")} type="password" autoComplete="off" field="storage-password"
        value={secret.password} onChange={(password) => setSecret({ ...secret, password })} />
      {error && <div className="banner warn">{error}</div>}
      <div className="row">
        <Button id="setup/restore/back-to-ways" name={t("Back")} look="quiet" effect="look" onPress={onBack} />
        <Button id="setup/restore/look" name={busy ? t("Looking …") : t("Look for copies")} icon="search" look="primary" effect="change" by="person" call="POST /api/setup/outside/copies" submit busy={busy}
          disabled={missing !== "" && t("Still missing: {fields}", { fields: missing })} onPress={look} />
      </div>
    </form>
  );
}

/** The node restarts as a member and receives the cluster's state, or with a restored state. */
function Joining({ onDone, restoring = false }: { onDone: () => void; restoring?: boolean }) {
  const t = useT();
  const ways = useWays();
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
        <Way names={restoring ? ways.restore : ways.join} at={restoring ? ways.restore.length : 2} say={<><span className="spinner" /> <b>{restoring ? t("Restoring …") : t("Connecting …")}</b></>} />
        <p className="muted small">{restoring ? t("This machine restarts with your OpsTend's data. Then you sign in with your existing account.") : t("This machine restarts and receives the data of your OpsTend. Then you sign in with your existing account.")}</p>
        {slow && restoring && <div className="banner warn">{t("This takes longer than usual. On this machine, `sudo journalctl -u opstend` shows why.")}</div>}
        {slow && !restoring && <div className="banner warn">{t("This takes longer than usual. Check that this machine can reach port 47471 of your other nodes, and that they can reach this one.")}</div>}
      </div>
    </Frame>
  );
}
