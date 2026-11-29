import { useState } from "react";
import { api } from "../api";
import { useT } from "../lib";

export function Login({ onDone, removed }: { onDone: () => void; removed?: boolean }) {
  const t = useT();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setError(null);
    try {
      await api.post("/api/session", { username, password });
      onDone();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <main style={{ display: "grid", placeItems: "center", minHeight: "100%", padding: 16 }}>
      <form className="card" style={{ width: "min(400px, 100%)", padding: 24, display: "grid", gap: 14 }} onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <div className="row"><img src="/brand/opstend.svg" alt="" width={40} /><h1 style={{ fontSize: "1.4rem" }}>OpsTend</h1></div>
        {removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
        <p className="muted">{t("Sign in.")}</p>
        <label className="lbl">{t("User name")}<input className="field" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} /></label>
        <label className="lbl">{t("Password")}<input className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        {error && <div className="banner warn">{error}</div>}
        <button className="btn primary" disabled={!username || !password}>{t("Sign in")}</button>
      </form>
    </main>
  );
}
