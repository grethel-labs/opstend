import { asset } from "../mode";
import { useState } from "react";
import { api, ApiError } from "../api";
import { Button, Field, Section, type ActionResult } from "../elements";
import { useT, type Island } from "../lib";
import { IslandBanner } from "./Island";
import "./people.css";

export function Login({ onDone, removed, oidc, island }: { onDone: () => void; removed?: boolean; oidc?: { label: string } | null; island?: Island | null }) {
  const t = useT();
  const refused = new URLSearchParams(window.location.search).get("signin_error");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [needsCode, setNeedsCode] = useState(false);
  const [code, setCode] = useState("");
  async function submit(): Promise<ActionResult> {
    setError(null);
    try {
      await api.post("/api/session", { username, password, code });
      onDone();
      return { ok: true };
    } catch (e) {
      const asked = e instanceof ApiError && e.body?.second_factor === true;
      const reason = String((e as Error).message);
      // The first answer only asks for the code: that is not an error to show.
      setError(asked && !code ? null : reason);
      if (asked) setNeedsCode(true);
      setCode("");
      return { ok: false, reason };
    }
  }
  const missing = [!username && t("User name"), !password && t("Password")].filter(Boolean).join(", ");
  return (
    <main className="door">
      <div className="door-card">
        <Section id="login" name={t("Sign in")} title="">
          <div className="stack">
            <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} height={40} /><h1>OpsTend</h1></div>
            {island && <IslandBanner island={island} journal={false} />}
            {removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
            <p className="muted">{t("Sign in.")}</p>
            {refused && <div className="banner warn" data-testid="signin-error">{refused}</div>}
            {oidc && (
              <form className="stack" action="/api/auth/oidc/login">
                <Button id="login/provider" name={t("Sign in with {provider}", { provider: oidc.label })} look="primary" effect="look" by="person" submit data-testid="oidc-sign-in"
                  onPress={() => window.location.assign("/api/auth/oidc/login")} />
                <p className="small muted door-or">{t("or with a local account")}</p>
              </form>
            )}
            <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
              <Field id="login/username" name={t("User name")} autoComplete="username" value={username} onChange={setUsername} />
              <Field id="login/password" name={t("Password")} type="password" autoComplete="current-password" value={password} onChange={setPassword} />
              {needsCode && <Field id="login/code" name={t("Code from your authenticator app")} field="code" secret inputMode="numeric" autoComplete="one-time-code" autoFocus
                help={t("A recovery code works too.")} value={code} onChange={setCode} />}
              {error && <div className="banner warn">{error}</div>}
              <Button id="login/sign-in" name={t("Sign in")} look={oidc ? "plain" : "primary"} effect="change" by="person" call="POST /api/session" submit
                disabled={missing !== "" && t("Still missing: {fields}", { fields: missing })} onPress={submit} />
            </form>
          </div>
        </Section>
      </div>
    </main>
  );
}
