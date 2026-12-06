import { asset } from "../mode";
import { useState } from "react";
import { api, ApiError } from "../api";
import { useT, type Island } from "../lib";
import { IslandBanner } from "./Island";

export function Login({ onDone, removed, oidc, island }: { onDone: () => void; removed?: boolean; oidc?: { label: string } | null; island?: Island | null }) {
  const t = useT();
  const refused = new URLSearchParams(window.location.search).get("signin_error");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [needsCode, setNeedsCode] = useState(false);
  const [code, setCode] = useState("");
  async function submit() {
    setError(null);
    try {
      await api.post("/api/session", { username, password, code });
      onDone();
    } catch (e) {
      const asked = e instanceof ApiError && e.body?.second_factor === true;
      // The first answer only asks for the code: that is not an error to show.
      setError(asked && !code ? null : String((e as Error).message));
      if (asked) setNeedsCode(true);
      setCode("");
    }
  }
  return (
    <main style={{ display: "grid", placeItems: "center", minHeight: "100%", padding: 16 }}>
      <form className="card" style={{ width: "min(400px, 100%)", padding: 24, display: "grid", gap: 14 }} onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} /><h1 style={{ fontSize: "1.4rem" }}>OpsTend</h1></div>
        {island && <IslandBanner island={island} journal={false} />}
        {removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
        <p className="muted">{t("Sign in.")}</p>
        {refused && <div className="banner warn" data-testid="signin-error">{refused}</div>}
        {oidc && (
          <>
            <a className="btn primary" href="/api/auth/oidc/login" data-testid="oidc-sign-in">{t("Sign in with {provider}", { provider: oidc.label })}</a>
            <p className="small muted" style={{ textAlign: "center" }}>{t("or with a local account")}</p>
          </>
        )}
        <label className="lbl">{t("User name")}<input className="field" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} /></label>
        <label className="lbl">{t("Password")}<input className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        {needsCode && (
          <label className="lbl">{t("Code from your authenticator app")}
            <input className="field" name="code" inputMode="numeric" autoComplete="one-time-code" autoFocus value={code} onChange={(e) => setCode(e.target.value)} />
            <span className="help">{t("A recovery code works too.")}</span></label>
        )}
        {error && <div className="banner warn">{error}</div>}
        <button className={oidc ? "btn" : "btn primary"} disabled={!username || !password}>{t("Sign in")}</button>
      </form>
    </main>
  );
}
