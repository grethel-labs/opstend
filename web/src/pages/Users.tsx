import { useState } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { NameReleases } from "../components/NameAccess";
import { Button, Choice, Dialog, Field, List, Section, State, Switch, useElement, type ActionResult } from "../elements";
import { useCan, useData, useSession, useT, useTn } from "../lib";
import "./people.css";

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

  async function submit(): Promise<ActionResult> {
    if (!edit) return { ok: false, reason: "" };
    setError(null);
    const confirmed = { your_password: mine };
    try {
      if (!edit.user) await api.post("/api/users", { ...confirmed, username: edit.username, password: edit.password, role: edit.role });
      else if (edit.remove) await api.post(`/api/users/${edit.user.id}/remove`, confirmed);
      else await api.put(`/api/users/${edit.user.id}`, { ...confirmed, role: edit.role, password: edit.password || null, remove_second_factor: edit.removeFactor, emergency: edit.makeEmergency || undefined });
      setEdit(null);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }

  const title = !edit ? "" : !edit.user ? t("Add an account") : edit.remove ? t("Remove {name}", { name: edit.user.name }) : t("Change {name}", { name: edit.user.name });
  const save = !edit?.user ? "POST /api/users" : edit.remove ? "POST /api/users/{}/remove" : "PUT /api/users/{}";
  return (
    <>
      <Section id="users/accounts" name={t("Accounts")} sub={t("Everyone signs in with their own account; the log shows who did what.")}
        action={<Button id="users/add" name={t("Add an account")} icon="plus" small look="primary" effect="look" onPress={() => open(null)} />}>
        <List id="users/accounts/list" name={t("Accounts")} items={data} idOf={(u) => encodeURIComponent(u.id)} nameOf={(u) => u.name}>{(u) => (
          <div className="person">
            <span className="person-name"><b>{u.name}</b> <span className="muted small">· {words[u.role].name}</span></span>
            <span className="row person-marks">
              {u.second_factor && <State tone="ok">{t("Second factor")}</State>}
              {u.emergency && <State tone="info">{t("Emergency account")}</State>}
              {u.source === "oidc" && <State tone="info">{t("Identity provider")}</State>}
            </span>
            <span className="row person-acts">
              {u.source !== "oidc" && <Button id={`users/accounts/list/${encodeURIComponent(u.id)}/change`} name={t("Change")} small effect="look" onPress={() => open(u)} />}
              {u.id !== session.user && !u.emergency && <Button id={`users/accounts/list/${encodeURIComponent(u.id)}/remove`} name={t("Remove")} small look="quiet" effect="look" onPress={() => open(u, true)} />}
            </span>
          </div>
        )}</List>
        {data.some((u) => u.emergency) && <p className="small muted" data-testid="emergency-note">{t("The emergency account is the way back in when everything else fails. It signs in with a password stored here, also when an identity provider is down or this machine is cut off, and it cannot be removed or demoted. Password lost? On a machine with a vote: sudo opstend emergency-reset")}</p>}
      </Section>
      {edit && (
        <Dialog id="users/edit" name={title} open onClose={() => setEdit(null)}
          footer={<><Button id="users/edit/cancel" name={t("Cancel")} effect="look" onPress={() => setEdit(null)} />
            <Button id="users/edit/save" name={edit.remove ? t("Remove") : t("Save")} look={edit.remove ? "danger" : "primary"} effect="change" by="person" call={save} onPress={submit} /></>}>
          <div className="stack">
            {error && <div className="banner warn small">{error}</div>}
            {edit.remove && <p className="small">{t("Their sessions and API tokens stop working at once.")}</p>}
            {!edit.user && <Field id="users/edit/username" name={t("User name")} field="new-user-name" autoComplete="off" value={edit.username} onChange={(username) => setEdit((now) => now && { ...now, username })} />}
            {!edit.remove && (
              <>
                <Field id="users/edit/password" name={edit.user ? t("New password for them (leave empty to keep it)") : t("Password for them")} type="password" field="new-user-password" autoComplete="new-password"
                  help={t("At least 12 characters. They can change it themselves under Sign-in security.")} value={edit.password} onChange={(password) => setEdit((now) => now && { ...now, password })} />
                <Choice id="users/edit/role" name={t("May")} field="new-user-role" value={edit.role}
                  help={edit.user?.emergency ? t("The emergency account stays an administrator. To change that, make another account the emergency account first.") : undefined}
                  disabled={edit.user?.emergency && t("The emergency account stays an administrator. To change that, make another account the emergency account first.")}
                  onChange={(role) => setEdit((now) => now && { ...now, role: role as Role })}
                  options={(["ai", "viewer", "operator", "admin"] as const).map((r) => ({ value: r, name: `${words[r].name}: ${words[r].help}` }))} />
                {edit.user && !edit.user.emergency && edit.user.source !== "oidc" && edit.role === "admin" && <Switch id="users/edit/emergency" name={t("Make this the emergency account (the current one becomes an ordinary account)")} field="make-emergency" on={edit.makeEmergency} onChange={(makeEmergency) => setEdit((now) => now && { ...now, makeEmergency })} />}
                {edit.user?.second_factor && <Switch id="users/edit/remove-factor" name={t("Remove their second factor (phone lost)")} on={edit.removeFactor} onChange={(removeFactor) => setEdit((now) => now && { ...now, removeFactor })} />}
              </>
            )}
            <ConfirmYourself id="users/edit/confirm" value={mine} onChange={setMine} />
          </div>
        </Dialog>
      )}
      <NameReleases />
      <OidcSettings />
    </>
  );
}

/** Your password, or for someone signed in at an identity provider: that sign-in. */
export function ConfirmYourself({ value, onChange, name = "admin-password", label, id }: { value: string; onChange: (v: string) => void; name?: string; label?: string; id?: string }) {
  const t = useT();
  const { session } = useSession();
  if (session.source === "oidc") return <p className="small muted">{t("Your sign-in at the identity provider confirms this if it is less than ten minutes old.")}</p>;
  return <Field id={id ?? `confirm/${name}`} name={label ?? t("Your own password, to confirm")} type="password" field={name} autoComplete="current-password" value={value} onChange={onChange} />;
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
  const planned = useElement({ id: "users/identity/import", kind: "section", name: t("Fill from an identity plan") });
  if (!data) return <Loading />;
  const f = form ?? data;
  const set = (patch: Partial<Oidc>) => setForm({ ...f, ...patch });
  const differentClient = f.issuer.trim().replace(/\/+$/, "") !== data.issuer || f.client_id !== data.client_id;
  async function importPlan(): Promise<ActionResult> {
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
      return { ok: true };
    } catch (e) {
      return failed(e);
    }
  }
  const failed = (e: unknown) => {
    const reason = String((e as Error).message);
    setNote({ ok: false, text: reason });
    return { ok: false as const, reason };
  };
  const settings = () => { const { has_secret: _h, callbacks: _c, ...rest } = f; return rest; };
  async function test(): Promise<ActionResult> {
    setNote(null);
    let r: { ok: boolean; error?: string; keys?: number; pkce?: boolean };
    try {
      r = await api.post("/api/identity/oidc/test", settings());
    } catch (e) {
      return failed(e);
    }
    setNote(r.ok ? { ok: true, text: tn("The provider answers: {keys} signing key, PKCE {pkce}.", "The provider answers: {keys} signing keys, PKCE {pkce}.", r.keys ?? 0, { keys: r.keys ?? 0, pkce: r.pkce ? t("yes") : t("no") }) } : { ok: false, text: r.error ?? "" });
    return r.ok ? { ok: true } : { ok: false, reason: r.error ?? "" };
  }
  async function save(): Promise<ActionResult> {
    setNote(null);
    try {
      await api.put("/api/identity/oidc", { settings: settings(), client_secret: secret || (clearSecret && differentClient ? "" : null), your_password: mine });
      setSecret(""); setClearSecret(false); setMine(""); setForm(null); reload();
      setNote({ ok: true, text: t("Saved.") });
      return { ok: true };
    } catch (e) {
      return failed(e);
    }
  }
  const needsSecret = data.has_secret && differentClient && !secret && !clearSecret;
  return (
    <Section id="users/identity" name={t("Sign in with your identity provider")} sub={t("OpenID Connect, for example authentik, Keycloak, Zitadel or Microsoft Entra ID. Groups decide the role; local accounts keep working, so one local administrator stays the way back in.")}>
      <div className="stack">
        <details {...planned} className="stack" data-zorec-private>
          <summary>{t("Fill from an identity plan")}</summary>
          <div className="stack">
            <Field id="users/identity/plan" name={t("Identity plan (JSON)")} lines={4} mono maxLength={128000} value={plan} onChange={setPlan} />
            <div><Button id="users/identity/fill" name={t("Fill settings")} effect="change" by="person" call="POST /api/identity/oidc/handoff" disabled={!plan.trim() && t("Paste the identity plan first.")} onPress={importPlan} /></div>
          </div>
        </details>
        <form className="stack" data-testid="oidc-settings" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <Switch id="users/identity/enabled" name={t("Offer it on the sign-in page")} field="oidc-enabled" on={f.enabled} onChange={(enabled) => set({ enabled })} />
          <Field id="users/identity/issuer" name={t("Address of the provider (issuer)")} field="oidc-issuer" placeholder="https://auth.example/application/o/opstend" value={f.issuer} onChange={(issuer) => set({ issuer })} />
          <div className="people-two">
            <Field id="users/identity/client-id" name={t("Client id")} field="oidc-client-id" value={f.client_id} onChange={(client_id) => set({ client_id })} />
            <Field id="users/identity/client-secret" name={t("Client secret (if the provider gives one)")} type="password" field="oidc-secret" autoComplete="off" value={secret} placeholder={data.has_secret ? t("unchanged") : ""} onChange={setSecret} />
          </div>
          {data.has_secret && differentClient && !secret && <Switch id="users/identity/clear-secret" name={t("Clear the previous client secret")} on={clearSecret} onChange={setClearSecret} />}
          <div className="stack small">
            <span>{t("Register these addresses at the provider as redirect URIs:")}</span>
            {data.callbacks.map((c) => <code key={c} className="mono people-long">{c}</code>)}
          </div>
          <Field id="users/identity/admins" name={t("Groups that become administrators")} field="oidc-admins" value={f.admins.join(", ")} onChange={(v) => set({ admins: list(v) })} />
          <Field id="users/identity/operators" name={t("Groups that become operators")} field="oidc-operators" value={f.operators.join(", ")} onChange={(v) => set({ operators: list(v) })} />
          <Field id="users/identity/viewers" name={t("Groups that may look")} field="oidc-viewers" value={f.viewers.join(", ")} onChange={(v) => set({ viewers: list(v) })} />
          <Field id="users/identity/ai" name={t("Groups that only make AI keys")} field="oidc-ai" placeholder="ai" value={(f.ai ?? []).join(", ")} onChange={(v) => set({ ai: list(v) })} />
          <details>
            <summary className="small">{t("More")}</summary>
            <div className="stack">
              <Field id="users/identity/groups-claim" name={t("Claim with the groups")} help={t("Usually groups; for Keycloak realm roles realm_access.roles.")} field="oidc-groups-claim" value={f.groups_claim} onChange={(groups_claim) => set({ groups_claim })} />
              <Field id="users/identity/scopes" name={t("Scopes")} field="oidc-scopes" value={f.scopes.join(" ")} onChange={(v) => set({ scopes: v.split(/\s+/).filter(Boolean) })} />
              <Field id="users/identity/label" name={t("Text on the button")} field="oidc-label" value={f.label} onChange={(label) => set({ label })} />
              <Field id="users/identity/ca" name={t("Certificate of a private CA (if the provider uses one)")} lines={3} mono field="oidc-ca" value={f.ca_pem ?? ""} onChange={(v) => set({ ca_pem: v || null })} />
            </div>
          </details>
          <ConfirmYourself id="users/identity/confirm" value={mine} onChange={setMine} />
          {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
          <div className="row">
            <Button id="users/identity/save" name={t("Save")} look="primary" effect="change" by="person" call="PUT /api/identity/oidc" submit disabled={needsSecret && t("Enter the new client secret, or clear the previous one.")} onPress={save} />
            <Button id="users/identity/test" name={t("Test the connection")} effect="change" by="person" call="POST /api/identity/oidc/test" onPress={test} />
          </div>
        </form>
      </div>
    </Section>
  );
}
