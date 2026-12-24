import { useState } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { Button, Field, Link, Section, State, Text, type ActionResult } from "../elements";
import { useData, useT, useTn } from "../lib";

type Factor = { second_factor: boolean; recovery_codes_left: number };
type NewKey = { key: string; uri: string; qr: string };

const AT = "account/second-factor";

/** The second factor at sign-in: set up with an authenticator app, or turn off. */
export function SignInSecurity() {
  const t = useT();
  const tn = useTn();
  const { data, reload, error: loadError } = useData<Factor>("/api/account/security", []);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState<NewKey | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (loadError) return <Text id={`${AT}/not-loaded`} name={t("Problem")} value={loadError}><div className="banner warn" role="alert">{loadError}</div></Text>;
  if (!data) return <Loading />;

  async function run(action: () => Promise<void>): Promise<ActionResult> {
    setError(null);
    try {
      await action();
      setCode("");
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  const setUp = () => run(async () => setSetup(await api.post<NewKey>("/api/account/second-factor", { password })));
  const turnOn = () => run(async () => {
    const done = await api.post<{ recovery_codes: string[] }>("/api/account/second-factor/confirm", { code });
    setSetup(null);
    setCodes(done.recovery_codes);
  });
  const newCodes = () => run(async () => setCodes((await api.post<{ recovery_codes: string[] }>("/api/account/second-factor/recovery-codes", { password, code })).recovery_codes));
  const turnOff = () => run(async () => {
    await api.post("/api/account/second-factor/off", { password, code });
    setPassword("");
    reload();
  });
  const passwordField = <Field id={`${AT}/password`} name={t("Your password")} type="password" field="account-password" autoComplete="current-password" value={password} onChange={setPassword} />;
  const codeField = <Field id={`${AT}/code`} name={t("Code")} secret field="second-factor-code" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={setCode} />;
  const short = code.replace(/\s/g, "").length < 6 && t("Enter the code first.");

  return (
    <Section id={AT} name={t("Second factor")} sub={t("Signing in then also asks for a code from an app on your phone. A stolen password alone is not enough.")}>
      <div className="stack">
        {error && <Text id={`${AT}/why`} name={t("Why nothing changed")} value={error}><div className="banner warn small" role="alert">{error}</div></Text>}
        {codes && (
          <div className="stack">
            <Text id={`${AT}/on`} name={t("Second factor")}><div className="banner ok small">{t("The second factor is on. Keep these recovery codes somewhere safe: each works once if your phone is gone. They are not shown again.")}</div></Text>
            <pre className="cmdout" data-testid="recovery-codes" data-zorec-private="">{codes.join("\n")}</pre>
            <div className="settings-more">
              <Button id={`${AT}/copy`} name={t("Copy")} icon="copy" small effect="look" by="person" onPress={() => navigator.clipboard?.writeText(codes.join("\n")).catch(() => undefined)} />
              <Button id={`${AT}/saved`} name={t("I have saved them")} look="primary" effect="draft" by="person" onPress={() => { setCodes(null); setPassword(""); reload(); }} />
            </div>
          </div>
        )}
        {!codes && !data.second_factor && !setup && (
          <form className="stack" onSubmit={(e) => { e.preventDefault(); void setUp(); }}>
            {passwordField}
            <div><Button id={`${AT}/set-up`} name={t("Set up")} look="primary" effect="change" by="person" call="POST /api/account/second-factor" submit onPress={setUp} /></div>
          </form>
        )}
        {!codes && !data.second_factor && setup && (
          <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!short) void turnOn(); }}>
            <p className="small">{t("Scan this with an authenticator app (for example Aegis, Google Authenticator or your password manager), then enter the code it shows.")}</p>
            <div className="stack" data-zorec-private="">
              <img src={setup.qr} alt={t("QR code with the key for your authenticator app")} width={200} height={200} />
              <p className="small muted">{t("Cannot scan? Type this key into the app:")} <code className="mono" data-testid="second-factor-key">{setup.key}</code> · <Link id={`${AT}/open-app`} name={t("Open in an app on this device")} href={setup.uri} /></p>
            </div>
            {codeField}
            <div className="settings-more">
              <Button id={`${AT}/turn-on`} name={t("Turn on")} look="primary" effect="change" by="person" call="POST /api/account/second-factor/confirm" submit disabled={short} onPress={turnOn} />
              <Button id={`${AT}/cancel`} name={t("Cancel")} look="quiet" effect="draft" onPress={() => setSetup(null)} />
            </div>
          </form>
        )}
        {!codes && data.second_factor && (
          <div className="stack">
            <Text id={`${AT}/left`} name={t("Second factor")} value={tn("On. {count} recovery code left.", "On. {count} recovery codes left.", data.recovery_codes_left)}>
              <State tone="ok">{tn("On. {count} recovery code left.", "On. {count} recovery codes left.", data.recovery_codes_left)}</State>
            </Text>
            {passwordField}
            {codeField}
            <div className="settings-more">
              <Button id={`${AT}/new-codes`} name={t("New recovery codes")} effect="change" by="person" call="POST /api/account/second-factor/recovery-codes" disabled={!code && t("Enter the code first.")} onPress={newCodes} />
              <Button id={`${AT}/turn-off`} name={t("Turn off")} look="danger" effect="change" by="person" call="POST /api/account/second-factor/off" disabled={!code && t("Enter the code first.")} onPress={turnOff} />
            </div>
          </div>
        )}
        <Text id={`${AT}/lost`} name={t("Second factor")} quiet><p className="small muted">{t("Phone and recovery codes both lost? On a node: sudo opstend second-factor-off <user name>. API tokens are separate and keep working.")}</p></Text>
      </div>
    </Section>
  );
}

/** Everyone changes their own password here. */
export function ChangePassword() {
  const t = useT();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  async function change(): Promise<ActionResult> {
    setNote(null);
    try {
      await api.put("/api/account/password", { current, new: next });
      setCurrent("");
      setNext("");
      setNote({ ok: true, text: t("Password changed. Your other sessions were signed out.") });
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setNote({ ok: false, text: reason });
      return { ok: false, reason };
    }
  }
  const short = next.length < 12 && t("At least 12 characters.");
  return (
    <Section id="account/password" name={t("Password")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!short) void change(); }}>
        {note && <Text id="account/password/said" name={t("Password")} value={note.text}><div className={note.ok ? "banner ok small" : "banner warn small"} role="status">{note.text}</div></Text>}
        <Field id="account/password/current" name={t("Current password")} type="password" field="current-password" autoComplete="current-password" value={current} onChange={setCurrent} />
        <Field id="account/password/new" name={t("New password")} help={t("At least 12 characters.")} type="password" field="new-password" autoComplete="new-password" value={next} onChange={setNext} />
        <div><Button id="account/password/change" name={t("Change password")} effect="change" by="person" call="PUT /api/account/password" submit disabled={short} onPress={change} /></div>
      </form>
    </Section>
  );
}
