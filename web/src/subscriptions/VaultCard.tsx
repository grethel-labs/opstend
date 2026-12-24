import { useCallback, useEffect, useId, useState, type ReactNode } from "react";
import { api, ApiError, type Job } from "../api";
import { Icon } from "../components/Icon";
import { Card, useJobFlow } from "../components/ui";
import { useLang, useT, useTn, when } from "../lib";
import { JobsLine } from "./JobsLine";
import type { Use, VaultState } from "./model";

export type { VaultState };

// GET /api/subscriptions/vault (administrators); never a value.
export type VaultNeed = { kind: string; collection: string | null; service: string | null };
export type VaultStatus = {
  connected: boolean; state: VaultState; organisation: string; collections: string[];
  last_sync: string | null; needs_you: VaultNeed[];
};
type Synced = { connected: boolean; state: VaultState; last_sync: string | null; changed: number; jobs?: string[] };

/** What the page says: the server's state, and "incomplete" for connected while the organisation
 * still lacks something (the server says setup for both). */
export type ShownState = VaultState | "incomplete";

/** Not connected is setup, whatever the server keeps; connected and setup is incomplete. */
export const shownState = (connected: boolean, state: VaultState): ShownState =>
  !connected ? "setup" : state === "setup" ? "incomplete" : state;

export const TONE: Record<ShownState, string> = {
  incomplete: "warn", pending: "plain", ok: "ok", setup: "plain", sign_in_failed: "bad", wrong_role: "bad", unreachable: "warn", unsupported: "warn",
};

export function useStateText() {
  const t = useT();
  return (s: ShownState): [string, string] => ({
    incomplete: [t("Something is missing"), t("OpsTend is connected, but the organisation is not set up fully yet; see Needs you below.")],
    pending: [t("Not read yet"), t("OpsTend has not read the password manager since it started; it does so within a quarter of an hour.")],
    ok: [t("Connected"), t("OpsTend reads the shared collections every quarter of an hour.")],
    setup: [t("Not connected"), t("Follow the steps below; OpsTend reads only what is shared with its own account.")],
    sign_in_failed: [t("Sign-in refused"), t("The password manager refused OpsTend's sign-in. Connect again with a new API key.")],
    wrong_role: [t("Wrong role"), t("OpsTend's account has a role above User and would see more than what is shared with it. OpsTend does not read it until the role is User.")],
    unreachable: [t("Cannot be read"), t("The password manager could not be read. Applications keep the values they have.")],
    unsupported: [t("Not readable here"), t("The password manager runs in a way OpsTend cannot read it yet (not as a container on Podman).")],
  } as Record<ShownState, [string, string]>)[s];
}

/** The password manager as a source: its state, what needs a person, the setup steps and the
 * sign-in that becomes a job. The client secret and the master password live only in this form
 * and are emptied as soon as they were sent, whatever the answer. */
export function VaultCard({ reload, uses, onState, onAnswer }: {
  reload: () => Promise<unknown>; uses: Use[]; onState?: (state: ShownState | null) => void;
  /** Told once the server has answered: from then on the card has its height. */
  onAnswer?: () => void;
}) {
  const t = useT();
  const lang = useLang();
  const text = useStateText();
  const flow = useJobFlow(() => "/subscriptions");
  const [status, setStatus] = useState<VaultStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [organisation, setOrganisation] = useState("OpsTend");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [password, setPassword] = useState("");
  const [absent, setAbsent] = useState(false);
  // A release without the route (404) shows no card; another failure is said.
  const load = useCallback(() => api.get<VaultStatus>("/api/subscriptions/vault").then((s) => { setStatus(s); setError(null); },
    (e: unknown) => (e instanceof ApiError && e.status === 404 ? setAbsent(true) : setError(String((e as Error).message ?? e)))), []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { onState?.(status ? shownState(status.connected, status.state) : null); }, [status, onState]);
  const answered = status !== null || absent || error !== null;
  useEffect(() => { if (answered) onAnswer?.(); }, [answered, onAnswer]);

  function connect(connected: boolean) {
    const sent = connected
      ? { connected, organisation, client_id: clientId, client_secret: clientSecret, password }
      : { connected };
    void flow.start(async () => {
      try {
        const made = await api.put<{ job: string }>("/api/subscriptions/vault", sent);
        return (await api.get<{ job: Job }>(`/api/jobs/${encodeURIComponent(made.job)}`)).job;
      } finally {
        setClientSecret("");
        setPassword("");
      }
    });
  }

  if (absent) return null;
  if (error && !status) return <Card title={t("Password manager")}><div className="banner warn" role="alert">{error}</div></Card>;
  if (!status) return null;
  // Without a connection there is nothing to read: the server answers its default state then.
  const state = shownState(status.connected, status.state);
  const [label, sentence] = text(state);
  const steps = [
    t("Vaultwarden has its public HTTPS address (its setting Domain)."),
    t("Create an organisation in Vaultwarden, for example \"OpsTend\"."),
    t("Invite an address of OpsTend's own into the organisation with the role User."),
    t("Create OpsTend's account with that address and give it a master password."),
    t("Confirm OpsTend's account in the organisation."),
    t("Create the collection \"Household\" and one per person, named like the person in the Directory; give OpsTend \"can view\" and each person their own."),
  ];
  return (
    <Card title={t("Password manager")}>
      <div className="stack" data-testid="sub-vault-card">
        <div className="row">
          <StatePill state={state} testId="sub-vault-state">{label}</StatePill>
          <span className="small">{sentence}</span>
        </div>
        {status.connected && (
          <span className="small muted">
            {t("Organisation {name}", { name: status.organisation })}
            {status.last_sync && <> · {state === "ok" ? t("read {when}", { when: when(status.last_sync, lang) }) : t("last read {when}", { when: when(status.last_sync, lang) })}</>}
            {status.collections.length > 0 && <> · {t("Collections: {names}", { names: status.collections.join(", ") })}</>}
          </span>
        )}
        {status.needs_you.length > 0 && (
          <div className="banner warn" data-testid="sub-vault-needs">
            <div className="stack">
              <b>{t("Needs you")}</b>
              <ul className="sub-used">{status.needs_you.map((n, i) => <li key={i}><VaultNeedText need={n} /></li>)}</ul>
            </div>
          </div>
        )}
        {status.connected ? (
          <div><button type="button" className="btn" disabled={flow.busy} onClick={() => connect(false)}>{t("Disconnect")}</button></div>
        ) : (
          <>
            <ol className="sub-setup" data-testid="sub-vault-steps">
              {steps.map((s, i) => <li key={i}>{s}</li>)}
              <li>
                <span>{t("Give OpsTend's personal API key (in the web vault under Account settings, Security, Keys) and its master password here. Until the job is approved, OpsTend keeps what you enter sealed; it is deleted if the job is refused or fails.")}</span>
                <form className="stack sub-form" autoComplete="off" onSubmit={(e) => { e.preventDefault(); connect(true); }}>
                  <label className="lbl">{t("Organisation")}<input className="field" name="vault-organisation" autoComplete="off" value={organisation} onChange={(e) => setOrganisation(e.target.value)} /></label>
                  <label className="lbl">{t("Client ID")}<input className="field mono" name="vault-client-id" autoComplete="off" spellCheck={false} placeholder="user.…" value={clientId} onChange={(e) => setClientId(e.target.value)} /></label>
                  <SecretField label={t("Client secret")} name="vault-client-secret" value={clientSecret} onChange={setClientSecret} />
                  <SecretField label={t("Master password")} name="vault-password" value={password} onChange={setPassword} />
                  <div><button className="btn primary" disabled={flow.busy || !clientId || !clientSecret || !password}>{t("Connect as a job")}</button></div>
                </form>
              </li>
            </ol>
          </>
        )}
        {status.connected && state !== "unsupported" && <ReadNow uses={uses} onRead={async () => { await load(); await reload(); }} />}
        {flow.dialog}
      </div>
    </Card>
  );
}

function VaultNeedText({ need }: { need: VaultNeed }) {
  const t = useT();
  const c = need.collection ?? "";
  const s = need.service ?? "";
  if (need.kind === "ambiguous") return <>{t("An entry in {collection} could be several services ({service}); give it the field \"opstend\" with the service's id.", { collection: c, service: s })}</>;
  if (need.kind === "duplicate_collection") return <>{t("Several collections are called {collection}; OpsTend reads none of them until one is renamed.", { collection: c })}</>;
  if (need.kind === "no_household") return <>{t("OpsTend sees no collection \"Household\" in the organisation. Create it if it is missing, and give OpsTend's account \"can view\" on it and on each person's collection; Vaultwarden takes this access away when the account's role changes.")}</>;
  if (need.kind === "no_organisation") return <>{t("OpsTend's account is not a member of the organisation it was connected to.")}</>;
  if (need.kind === "not_confirmed") return <>{t("OpsTend's account is not confirmed in the organisation yet.")}</>;
  return <>{[need.kind, c, s].filter(Boolean).join(" · ")}</>;
}

/** The state as a pill; what needs a look carries the warning sign too, never the colour alone. */
export function StatePill({ state, testId, children }: { state: ShownState; testId: string; children: ReactNode }) {
  const tone = TONE[state];
  const sign = tone === "warn" || tone === "bad";
  return (
    <span className={`pill ${tone}${sign ? " signed" : ""}`} data-testid={testId}>
      {sign && <Icon name="alert" size={12} />}{children}
    </span>
  );
}

/** A field for a secret being typed: hidden by default, an eye button shows what was typed. The
 * value stays in the form's own state only. */
function SecretField({ label, name, value, onChange }: { label: string; name: string; value: string; onChange: (v: string) => void }) {
  const t = useT();
  const [shown, setShown] = useState(false);
  const id = useId();
  return (
    <div className="lbl">
      <label htmlFor={id}>{label}</label>
      <span className="secret-field">
        <input id={id} className="field" type={shown ? "text" : "password"} name={name} autoComplete="new-password" spellCheck={false}
          value={value} onChange={(e) => onChange(e.target.value)} />
        <button type="button" className="btn small" aria-pressed={shown} aria-label={t("Show what is typed in {field}", { field: label })}
          onClick={() => setShown(!shown)}><Icon name="eye" size={16} /></button>
      </span>
    </div>
  );
}

/** Read the password manager now instead of at its next quarter hour (operators). */
export function ReadNow({ onRead, uses }: { onRead: () => Promise<unknown>; uses: Use[] }) {
  const t = useT();
  const tn = useTn();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Synced | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function read() {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setDone(await api.post<Synced>("/api/subscriptions/sync", {}));
      await onRead();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="stack" data-testid="sub-read-now">
      <div><button type="button" className="btn" disabled={busy} onClick={() => void read()}>{busy ? t("Reading …") : t("Read now")}</button></div>
      {done && <span className="small" role="status">{done.connected ? tn("Read: {count} entry changed.", "Read: {count} entries changed.", done.changed) : t("The password manager is not connected.")}</span>}
      {done && <JobsLine ids={done.jobs ?? []} canSeeJobs uses={uses} />}
      {error && <div className="banner warn" role="alert">{error}</div>}
    </div>
  );
}
