import { useState } from "react";
import { api } from "../api";
import { Card, Dialog, Loading, Pill } from "../components/ui";
import { Icon } from "../components/Icon";
import { useCan, useData, useSession, useT, useTn } from "../lib";

type Role = "ai" | "viewer" | "operator" | "admin";
type User = { id: string; name: string; role: Role; second_factor: boolean; created_at: string | null; source?: "local" | "oidc"; emergency?: boolean };
type Edit = { user: User | null; username: string; password: string; role: Role; removeFactor: boolean; remove: boolean; makeEmergency: boolean };

export function useRoleWords() {
  const t = useT();
  return {
    ai: { name: t("AI user"), help: t("Only makes their own API keys for the AI models; sees nothing of the fleet.") },
    viewer: { name: t("Viewer"), help: t("Sees everything, changes nothing.") },
    operator: { name: t("Operator"), help: t("Also changes systems and approves jobs.") },
    admin: { name: t("Administrator"), help: t("Also manages accounts, the cluster, settings and consoles.") },
  };
}

/** The people who may use this OpsTend. */
export function Users() {
  const t = useT();
  const words = useRoleWords();
  const isAdmin = useCan("admin");
  const { session } = useSession();
  const { data, reload } = useData<User[]>(isAdmin ? "/api/users" : null, []);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [mine, setMine] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return <div className="banner">{t("Only administrators can manage accounts.")}</div>;
  if (!data) return <Loading />;
  const open = (user: User | null, remove = false) => {
    setError(null);
    setMine("");
    setEdit({ user, username: "", password: "", role: user?.role ?? "viewer", removeFactor: false, remove, makeEmergency: false });
  };

  async function submit() {
    if (!edit) return;
    setError(null);
    const confirmed = { your_password: mine };
    try {
      if (!edit.user) await api.post("/api/users", { ...confirmed, username: edit.username, password: edit.password, role: edit.role });
      else if (edit.remove) await api.post(`/api/users/${edit.user.id}/remove`, confirmed);
      else await api.put(`/api/users/${edit.user.id}`, { ...confirmed, role: edit.role, password: edit.password || null, remove_second_factor: edit.removeFactor, emergency: edit.makeEmergency || undefined });
      setEdit(null);
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }

  const title = !edit ? "" : !edit.user ? t("Add an account") : edit.remove ? t("Remove {name}", { name: edit.user.name }) : t("Change {name}", { name: edit.user.name });
  return (
    <>
      <Card title={t("Accounts")} sub={t("Everyone signs in with their own account; the log shows who did what.")} flush
        action={<button className="btn small primary" onClick={() => open(null)}><Icon name="plus" size={14} />{t("Add an account")}</button>}>
        {data.map((u) => (
          <div key={u.id} className="item">
            <div className="row between">
              <span><b>{u.name}</b> <span className="muted small">· {words[u.role].name}</span> {u.second_factor && <Pill state="ok">{t("Second factor")}</Pill>} {u.emergency && <Pill state="info">{t("Emergency account")}</Pill>} {u.source === "oidc" && <Pill state="info">{t("Identity provider")}</Pill>}</span>
              <span className="row">
                {u.source !== "oidc" && <button className="btn small" onClick={() => open(u)}>{t("Change")}</button>}
                {u.id !== session.user && !u.emergency && <button className="btn small ghost" onClick={() => open(u, true)}>{t("Remove")}</button>}
              </span>
            </div>
          </div>
        ))}
        {data.some((u) => u.emergency) && <div className="item"><p className="small muted" data-testid="emergency-note">{t("The emergency account is the way back in when everything else fails. It signs in with a password stored here, also when an identity provider is down or this machine is cut off, and it cannot be removed or demoted. Password lost? On a machine with a vote: sudo opstend emergency-reset")}</p></div>}
      </Card>
      {edit && (
        <Dialog open onClose={() => setEdit(null)} title={title}
          footer={<><button className="btn" onClick={() => setEdit(null)}>{t("Cancel")}</button>
            <button className={edit.remove ? "btn danger" : "btn primary"} onClick={submit}>{edit.remove ? t("Remove") : t("Save")}</button></>}>
          <div className="stack">
            {error && <div className="banner warn small">{error}</div>}
            {edit.remove && <p className="small">{t("Their sessions and API tokens stop working at once.")}</p>}
            {!edit.user && <label className="lbl">{t("User name")}<input className="field" name="new-user-name" autoComplete="off" value={edit.username} onChange={(e) => setEdit({ ...edit, username: e.target.value })} /></label>}
            {!edit.remove && (
              <>
                <label className="lbl">{edit.user ? t("New password for them (leave empty to keep it)") : t("Password for them")}
                  <span className="help">{t("At least 12 characters. They can change it themselves under Sign-in security.")}</span>
                  <input className="field" type="password" name="new-user-password" autoComplete="new-password" value={edit.password} onChange={(e) => setEdit({ ...edit, password: e.target.value })} /></label>
                <label className="lbl">{t("May")}
                  {edit.user?.emergency && <span className="help">{t("The emergency account stays an administrator. To change that, make another account the emergency account first.")}</span>}
                  <select className="field" name="new-user-role" disabled={!!edit.user?.emergency} value={edit.role} onChange={(e) => setEdit({ ...edit, role: e.target.value as Role })}>
                    {(["ai", "viewer", "operator", "admin"] as const).map((r) => <option key={r} value={r}>{words[r].name}: {words[r].help}</option>)}
                  </select></label>
                {edit.user && !edit.user.emergency && edit.user.source !== "oidc" && edit.role === "admin" && <label className="chk"><input type="checkbox" name="make-emergency" checked={edit.makeEmergency} onChange={(e) => setEdit({ ...edit, makeEmergency: e.target.checked })} />{t("Make this the emergency account (the current one becomes an ordinary account)")}</label>}
                {edit.user?.second_factor && <label className="chk"><input type="checkbox" checked={edit.removeFactor} onChange={(e) => setEdit({ ...edit, removeFactor: e.target.checked })} />{t("Remove their second factor (phone lost)")}</label>}
              </>
            )}
            <ConfirmYourself value={mine} onChange={setMine} />
          </div>
        </Dialog>
      )}
      <OidcSettings />
    </>
  );
}

/** Your password, or for someone signed in at an identity provider: that sign-in. */
export function ConfirmYourself({ value, onChange, name = "admin-password", label }: { value: string; onChange: (v: string) => void; name?: string; label?: string }) {
  const t = useT();
  const { session } = useSession();
  if (session.source === "oidc") return <p className="small muted">{t("Your sign-in at the identity provider confirms this if it is less than ten minutes old.")}</p>;
  return <label className="lbl">{label ?? t("Your own password, to confirm")}<input className="field" type="password" name={name} autoComplete="current-password" value={value} onChange={(e) => onChange(e.target.value)} /></label>;
}

type Oidc = { enabled: boolean; issuer: string; client_id: string; scopes: string[]; groups_claim: string; admins: string[]; operators: string[]; viewers: string[]; ai?: string[]; label: string; ca_pem: string | null; has_secret: boolean; callbacks: string[] };
const list = (text: string) => text.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

/** Signing in with an identity provider (OpenID Connect). */
function OidcSettings() {
  const t = useT();
  const tn = useTn();
  const { data, reload } = useData<Oidc>("/api/identity/oidc", []);
  const [form, setForm] = useState<Oidc | null>(null);
  const [secret, setSecret] = useState("");
  const [clearSecret, setClearSecret] = useState(false);
  const [plan, setPlan] = useState("");
  const [mine, setMine] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  if (!data) return <Loading />;
  const f = form ?? data;
  const set = (patch: Partial<Oidc>) => setForm({ ...f, ...patch });
  const differentClient = f.issuer.trim().replace(/\/+$/, "") !== data.issuer || f.client_id !== data.client_id;
  async function importPlan() {
    setNote(null);
    try {
      const draft = await api.post<Pick<Oidc, "issuer" | "client_id" | "scopes">>("/api/identity/oidc/handoff", { plan_json: plan });
      const changed = draft.issuer !== f.issuer || draft.client_id !== f.client_id;
      if (changed) {
        set({ ...draft, enabled: false, admins: [], operators: [], viewers: [], ai: [], groups_claim: "groups", ca_pem: draft.issuer === f.issuer ? f.ca_pem : null });
        setSecret("");
        setClearSecret(false);
      } else set(draft);
      setPlan("");
      setNote({ ok: true, text: t("Identity settings filled. Review the groups before saving.") });
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  const settings = () => { const { has_secret: _h, callbacks: _c, ...rest } = f; return rest; };
  async function test() {
    setNote(null);
    const r = await api.post<{ ok: boolean; error?: string; keys?: number; pkce?: boolean }>("/api/identity/oidc/test", settings());
    setNote(r.ok ? { ok: true, text: tn("The provider answers: {keys} signing key, PKCE {pkce}.", "The provider answers: {keys} signing keys, PKCE {pkce}.", r.keys ?? 0, { keys: r.keys ?? 0, pkce: r.pkce ? t("yes") : t("no") }) } : { ok: false, text: r.error ?? "" });
  }
  async function save() {
    setNote(null);
    try {
      await api.put("/api/identity/oidc", { settings: settings(), client_secret: secret || (clearSecret && differentClient ? "" : null), your_password: mine });
      setSecret(""); setClearSecret(false); setMine(""); setForm(null); reload();
      setNote({ ok: true, text: t("Saved.") });
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  return (
    <Card title={t("Sign in with your identity provider")} sub={t("OpenID Connect, for example authentik, Keycloak, Zitadel or Microsoft Entra ID. Groups decide the role; local accounts keep working, so one local administrator stays the way back in.")}>
      <details className="stack" data-zorec="oidc-import" data-zorec-private>
        <summary>{t("Fill from an identity plan")}</summary>
        <label className="lbl">{t("Identity plan (JSON)")}
          <textarea className="field mono" rows={4} maxLength={128000} value={plan} onChange={(e) => setPlan(e.target.value)} />
        </label>
        <button type="button" className="btn" disabled={!plan.trim()} onClick={importPlan}>{t("Fill settings")}</button>
      </details>
      <form className="stack" data-testid="oidc-settings" data-zorec-manual onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label className="chk"><input type="checkbox" name="oidc-enabled" checked={f.enabled} onChange={(e) => set({ enabled: e.target.checked })} />{t("Offer it on the sign-in page")}</label>
        <label className="lbl">{t("Address of the provider (issuer)")}<input className="field" name="oidc-issuer" placeholder="https://auth.example/application/o/opstend" value={f.issuer} onChange={(e) => set({ issuer: e.target.value })} /></label>
        <div className="row wrap">
          <label className="lbl" style={{ flex: 1, minWidth: 200 }}>{t("Client id")}<input className="field" name="oidc-client-id" value={f.client_id} onChange={(e) => set({ client_id: e.target.value })} /></label>
          <label className="lbl" style={{ flex: 1, minWidth: 200 }}>{t("Client secret (if the provider gives one)")}<input className="field" type="password" name="oidc-secret" autoComplete="off" value={secret} placeholder={data.has_secret ? t("unchanged") : ""} onChange={(e) => setSecret(e.target.value)} /></label>
        </div>
        {data.has_secret && differentClient && !secret && <label className="chk">
          <input type="checkbox" checked={clearSecret} onChange={(e) => setClearSecret(e.target.checked)} />
          {t("Clear the previous client secret")}
        </label>}
        <div className="stack small">
          <span>{t("Register these addresses at the provider as redirect URIs:")}</span>
          {data.callbacks.map((c) => <code key={c} className="mono">{c}</code>)}
        </div>
        <label className="lbl">{t("Groups that become administrators")}<input className="field" name="oidc-admins" value={f.admins.join(", ")} onChange={(e) => set({ admins: list(e.target.value) })} /></label>
        <label className="lbl">{t("Groups that become operators")}<input className="field" name="oidc-operators" value={f.operators.join(", ")} onChange={(e) => set({ operators: list(e.target.value) })} /></label>
        <label className="lbl">{t("Groups that may look")}<input className="field" name="oidc-viewers" value={f.viewers.join(", ")} onChange={(e) => set({ viewers: list(e.target.value) })} /></label>
        <label className="lbl">{t("Groups that only make AI keys")}<input className="field" name="oidc-ai" value={(f.ai ?? []).join(", ")} onChange={(e) => set({ ai: list(e.target.value) })} placeholder="ai" /></label>
        <details>
          <summary className="small">{t("More")}</summary>
          <div className="stack">
            <label className="lbl">{t("Claim with the groups")}<span className="help">{t("Usually groups; for Keycloak realm roles realm_access.roles.")}</span><input className="field" name="oidc-groups-claim" value={f.groups_claim} onChange={(e) => set({ groups_claim: e.target.value })} /></label>
            <label className="lbl">{t("Scopes")}<input className="field" name="oidc-scopes" value={f.scopes.join(" ")} onChange={(e) => set({ scopes: e.target.value.split(/\s+/).filter(Boolean) })} /></label>
            <label className="lbl">{t("Text on the button")}<input className="field" name="oidc-label" value={f.label} onChange={(e) => set({ label: e.target.value })} /></label>
            <label className="lbl">{t("Certificate of a private CA (if the provider uses one)")}<textarea className="field mono" rows={3} name="oidc-ca" value={f.ca_pem ?? ""} onChange={(e) => set({ ca_pem: e.target.value || null })} /></label>
          </div>
        </details>
        <ConfirmYourself value={mine} onChange={setMine} />
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <div className="row">
          <button className="btn primary" disabled={data.has_secret && differentClient && !secret && !clearSecret}>{t("Save")}</button>
          <button type="button" className="btn" onClick={test}>{t("Test the connection")}</button>
        </div>
      </form>
    </Card>
  );
}
