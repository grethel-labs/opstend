import { useState } from "react";
import { api } from "../api";
import { Card, Loading } from "../components/ui";
import { Icon } from "../components/Icon";
import { useData, useT, useTn } from "../lib";

type State = { second_factor: boolean; recovery_codes_left: number };
type NewKey = { key: string; uri: string; qr: string };

/** The second factor at sign-in: set up with an authenticator app, or turn off. */
export function SignInSecurity() {
  const t = useT();
  const tn = useTn();
  const { data, reload, error: loadError } = useData<State>("/api/account/security", []);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState<NewKey | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (loadError) return <div className="banner warn">{loadError}</div>;
  if (!data) return <Loading />;

  async function run(action: () => Promise<void>) {
    setError(null);
    try {
      await action();
      setCode("");
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const passwordField = (
    <label className="lbl">{t("Your password")}<input className="field" type="password" name="account-password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
  );
  const codeField = (
    <label className="lbl">{t("Code")}<input className="field" name="second-factor-code" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} /></label>
  );

  return (
    <Card title={t("Second factor")} sub={t("Signing in then also asks for a code from an app on your phone. A stolen password alone is not enough.")}>
      <div className="stack">
        {error && <div className="banner warn small">{error}</div>}
        {codes && (
          <div className="stack">
            <div className="banner ok small">{t("The second factor is on. Keep these recovery codes somewhere safe: each works once if your phone is gone. They are not shown again.")}</div>
            <pre className="cmdout" data-testid="recovery-codes">{codes.join("\n")}</pre>
            <div className="row">
              <button type="button" className="btn" onClick={() => navigator.clipboard?.writeText(codes.join("\n")).catch(() => undefined)}><Icon name="copy" size={14} />{t("Copy")}</button>
              <button className="btn primary" onClick={() => { setCodes(null); setPassword(""); reload(); }}>{t("I have saved them")}</button>
            </div>
          </div>
        )}
        {!codes && !data.second_factor && !setup && (
          <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => setSetup(await api.post<NewKey>("/api/account/second-factor", { password }))); }}>
            {passwordField}
            <div><button className="btn primary">{t("Set up")}</button></div>
          </form>
        )}
        {!codes && !data.second_factor && setup && (
          <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { const done = await api.post<{ recovery_codes: string[] }>("/api/account/second-factor/confirm", { code }); setSetup(null); setCodes(done.recovery_codes); }); }}>
            <p className="small">{t("Scan this with an authenticator app (for example Aegis, Google Authenticator or your password manager), then enter the code it shows.")}</p>
            <img src={setup.qr} alt={t("QR code with the key for your authenticator app")} width={200} height={200} />
            <p className="small muted">{t("Cannot scan? Type this key into the app:")} <code className="mono" data-testid="second-factor-key">{setup.key}</code> · <a href={setup.uri}>{t("Open in an app on this device")}</a></p>
            {codeField}
            <div className="row"><button className="btn primary" disabled={code.replace(/\s/g, "").length < 6}>{t("Turn on")}</button><button type="button" className="btn ghost" onClick={() => setSetup(null)}>{t("Cancel")}</button></div>
          </form>
        )}
        {!codes && data.second_factor && (
          <div className="stack">
            <div className="banner ok small">{tn("On. {count} recovery code left.", "On. {count} recovery codes left.", data.recovery_codes_left)}</div>
            {passwordField}
            {codeField}
            <div className="row">
              <button className="btn" disabled={!code} onClick={() => run(async () => setCodes((await api.post<{ recovery_codes: string[] }>("/api/account/second-factor/recovery-codes", { password, code })).recovery_codes))}>{t("New recovery codes")}</button>
              <button className="btn danger" disabled={!code} onClick={() => run(async () => { await api.post("/api/account/second-factor/off", { password, code }); setPassword(""); reload(); })}>{t("Turn off")}</button>
            </div>
          </div>
        )}
        <p className="small muted">{t("Phone and recovery codes both lost? On a node: sudo opstend second-factor-off <user name>. API tokens are separate and keep working.")}</p>
      </div>
    </Card>
  );
}

/** Everyone changes their own password here. */
export function ChangePassword() {
  const t = useT();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  async function change() {
    setNote(null);
    try {
      await api.put("/api/account/password", { current, new: next });
      setCurrent("");
      setNext("");
      setNote({ ok: true, text: t("Password changed. Your other sessions were signed out.") });
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  return (
    <Card title={t("Password")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); change(); }}>
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <label className="lbl">{t("Current password")}<input className="field" type="password" name="current-password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} /></label>
        <label className="lbl">{t("New password")}<span className="help">{t("At least 12 characters.")}</span><input className="field" type="password" name="new-password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} /></label>
        <div><button className="btn" disabled={next.length < 12}>{t("Change password")}</button></div>
      </form>
    </Card>
  );
}
