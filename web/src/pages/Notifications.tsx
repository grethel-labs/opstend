import { useEffect, useState } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { Button, Section, Text, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, useTn } from "../lib";
import { LANGUAGES } from "../languages";
import { Band } from "./settings/Band";
import { Described } from "./settings/Described";
import { useDraft, useSettings, type Draft, type Entry } from "./settings/draft";

type Account = { id: string; name: string; role: string };
const at = (name: string) => `notifications/${name}`;
const PORTS: Record<string, number> = { tls: 465, starttls: 587, none: 25 };

/** Where OpsTend tells your phone that it needs you. */
export function Notifications() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { entries, error, reload } = useSettings();
  if (!isAdmin) return <BrowserPush />;
  if (error) return <Text id="notifications/not-loaded" name={t("Problem")} value={error}><div className="banner warn" role="alert">{error}</div></Text>;
  if (!entries) return <Loading />;
  return (
    <>
      <Channel entries={entries} reload={reload} />
      <BrowserPush />
    </>
  );
}

function Channel({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const lang = useLang();
  const draft = useDraft(entries, reload);
  const { data: accounts } = useData<Account[]>("/api/users", []);
  const [sent, setSent] = useState<{ ok: boolean; text: string } | null>(null);
  const kind = draft.value(at("way"));
  const email = kind === "email";
  const token = draft.secrets[at("token")] ?? "";
  const mail = t("E-mail");
  const approvers = (accounts ?? []).filter((a) => a.role !== "viewer");
  const field = (name: string, extra: Partial<Parameters<typeof Described>[0]> = {}) => <Described draft={draft} id={at(name)} {...extra} />;

  // What a channel that was never set up gets along, so a first save does not need them typed.
  const also = () => ({
    ...(!draft.holds(at("topic")) && !draft.changed.includes(at("language")) && draft.holds(at("language")) !== lang ? { [at("language")]: lang } : {}),
    ...(!draft.holds(at("app-address")) && !draft.changed.includes(at("app-address")) ? { [at("app-address")]: window.location.origin } : {}),
  });
  async function test() {
    try {
      await api.post("/api/notifications/test", {});
      setSent({ ok: true, text: t("Test message sent. Check your phone.") });
    } catch (e) {
      setSent({ ok: false, text: (e as Error).message });
    }
  }
  const saveAndTest = async (): Promise<ActionResult> => {
    setSent(null);
    if (draft.count) return draft.save(also(), test);
    await test();
    return { ok: true };
  };
  const tokenName = email ? t("Password") : kind === "webhook" ? t("Signing secret") : t("Access token (if the server needs one)");
  const make = (made: string) => draft.setSecret(at("token"), made);

  return (
    <Section id="notifications" name={t("Notifications on your phone")} sub={t("When something needs you or waits for your approval. Each is sent once, after it has lasted two minutes. Names of machines and applications are sent, never secrets or logs.")}>
      {field("enabled", { field: "notifications-enabled" })}
      {field("way", { field: "notifications-kind" })}
      {email ? (
        <>
          {field("mail/server", { under: mail, field: "notifications-smtp-host" })}
          {field("mail/port", { under: mail, field: "notifications-smtp-port" })}
          {field("mail/encryption", { under: mail, field: "notifications-smtp-security", after: (v) => draft.set(at("mail/port"), PORTS[v]) })}
          {draft.value(at("mail/encryption")) === "none" && <Warning id="notifications/plain" text={t("Without encryption, the password and the messages travel readable. Use this only for a mail server on this machine or your own network.")} />}
          {field("mail/user", { under: mail, field: "notifications-smtp-user" })}
          {field("mail/sender", { under: mail, field: "notifications-mail-from" })}
          {field("mail/recipients", { under: mail, field: "notifications-mail-to" })}
        </>
      ) : (
        field("server", { field: "notifications-url", help: t("For example {url}", { url: kind === "ntfy" ? "https://ntfy.sh" : "https://example.org/hook" }) })
      )}
      {kind === "ntfy" && (
        <>
          {field("topic", { field: "notifications-topic" })}
          <div className="settings-more">
            <Button id="notifications/topic/random" name={t("Make a random one")} effect="draft" onPress={() => draft.set(at("topic"), randomTopic())} />
            <Text id="notifications/topic/how" name={t("How to subscribe")} quiet>{t("In the ntfy app: add a subscription with this topic and, if it is not ntfy.sh, the server address.")}</Text>
          </div>
        </>
      )}
      {field("token", { name: tokenName, field: "notifications-token", help: kind === "webhook" ? t("Messages are signed as the Standard Webhooks specification describes (webhook-id, webhook-timestamp, webhook-signature), so your service can check that they come from OpsTend. Its libraries take this secret as it is.") : undefined })}
      {kind === "webhook" && (
        <div className="settings-more">
          <Button id="notifications/token/make" name={t("Make one")} effect="draft" by="person" onPress={() => make(newSecret())} />
          {token.startsWith("whsec_") && <><code className="settings-made" data-zorec-private="">{token}</code><span className="small muted">{t("Copy it into your service now; after saving it is not shown again.")}</span></>}
        </div>
      )}
      {field("language", { field: "notifications-language", options: (entries.get(at("language"))?.limits.options ?? []).map((o) => ({ value: String(o.value), name: LANGUAGES.find((l) => l.code === o.value)?.name ?? o.label })) })}
      {field("app-address", { field: "notifications-app-url", help: t("For example {url}", { url: window.location.origin }) })}
      {field("scheduled-updates", { field: "notifications-scheduled-updates" })}
      {field("approve/links", {
        field: "notifications-approve-links",
        help: t("A change that waits for approval comes with a link. It shows the change; one press approves or rejects it, once, within four hours. Changes that need an administrator are never approved this way. Turning this off makes every link sent so far invalid."),
      })}
      <ApproveAs draft={draft} approvers={approvers} />
      {draft.value(at("approve/links")) === true && kind === "ntfy" && <Warning id="notifications/links" text={t("On a public ntfy server, everybody who knows the topic sees the links. Use your own server or one with access control.")} />}
      {sent && <Text id="notifications/test-said" name={t("Test message")} value={sent.text}><div className={sent.ok ? "banner ok small" : "banner warn small"} role="status">{sent.text}</div></Text>}
      <div className="settings-more">
        <Button id="notifications/test" name={t("Save and send a test")} effect="change" by="person" call="POST /api/notifications/test" onPress={saveAndTest} />
      </div>
      <Band id="notifications/band" draft={draft} save={() => { setSent(null); return draft.save(also()); }} />
    </Section>
  );
}

/** Turning links on picks an account at once: links always approve as one. */
function ApproveAs({ draft, approvers }: { draft: Draft; approvers: Account[] }) {
  const t = useT();
  const on = draft.value(at("approve/links")) === true;
  const chosen = draft.value(at("approve/account"));
  const first = approvers[0]?.id;
  useEffect(() => { if (on && !chosen && first) draft.set(at("approve/account"), first); }, [on, chosen, first]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!on) return null;
  return <Described draft={draft} id={at("approve/account")} field="notifications-approve-as"
    help={t("Whoever holds the message can approve as this account. Browser notifications approve as the person who turned them on.")}
    options={approvers.map((a) => ({ value: a.id, name: `${a.name} (${a.role === "admin" ? t("Administrator") : t("Operator")})` }))} />;
}

function Warning({ id, text }: { id: string; text: string }) {
  const t = useT();
  return <Text id={id} name={t("Risk")} value={text}><div className="banner warn small" role="note">{text}</div></Text>;
}

type PushState = { key: string; endpoints: string[] };

/** Notifications in this browser (Web Push), for every signed-in person. */
function BrowserPush() {
  const t = useT();
  const tn = useTn();
  const [state, setState] = useState<PushState | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const supported = "serviceWorker" in navigator && "PushManager" in window && window.isSecureContext;
  // Which subscription is this browser's: remembered here, so that opening the page does
  // not wake the browser's push service (WebKit without one stalls the whole page).
  const [own, setOwn] = useState<string | null>(() => remembered());
  useEffect(() => {
    if (!supported) return;
    api.get<PushState>("/api/push").then(setState).catch(() => undefined);
  }, []);
  const on = Boolean(own && state?.endpoints.includes(own));
  const said = (e: unknown) => setNote({ ok: false, text: (e as Error).message });

  async function turnOn() {
    setNote(null);
    try {
      if ((await Notification.requestPermission()) !== "granted") {
        setNote({ ok: false, text: t("The browser does not allow notifications for this page. Allow them in its site settings.") });
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      const sub = (await reg.pushManager.getSubscription()) ?? await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: fromB64(state!.key) });
      await api.post("/api/push/subscriptions", sub.toJSON());
      remember(sub.endpoint);
      setOwn(sub.endpoint);
      setState(await api.get<PushState>("/api/push"));
      setNote({ ok: true, text: t("This browser now receives notifications.") });
    } catch (e) {
      said(e);
    }
  }

  async function turnOff() {
    setNote(null);
    try {
      const sub = await (await navigator.serviceWorker.ready).pushManager.getSubscription().catch(() => null);
      const endpoint = sub?.endpoint ?? own;
      if (endpoint) await api.post("/api/push/unsubscribe", { endpoint, keys: {} });
      await sub?.unsubscribe().catch(() => undefined);
      remember(null);
      setOwn(null);
      setState(await api.get<PushState>("/api/push"));
    } catch (e) {
      said(e);
    }
  }

  async function test() {
    setNote(null);
    try {
      await api.post("/api/push/test", {});
      setNote({ ok: true, text: t("Test message sent. Check your phone.") });
    } catch (e) {
      said(e);
    }
  }

  const cannot = t("This browser cannot receive notifications here. It needs a trusted HTTPS address; on iPhone and iPad, add OpsTend to the home screen first.");
  const count = state && state.endpoints.length > 0 ? tn("{count} of your browsers receives notifications.", "{count} of your browsers receive notifications.", state.endpoints.length) : "";
  const person = async (work: () => unknown) => { await work(); return { ok: true as const }; };
  return (
    <Section id="push" name={t("Notifications in this browser")} sub={t("On this phone or computer, without an extra app. The message is encrypted for this browser; its push service cannot read it.")}>
      <div className="stack">
        {!supported ? (
          <Text id="push/cannot" name={t("Notifications in this browser")} value={cannot}><div className="banner small">{cannot}</div></Text>
        ) : (
          <div className="settings-more">
            {on ? <Button id="push/off" name={t("Turn off in this browser")} effect="change" by="person" data-testid="push-off" onPress={() => person(turnOff)} />
              : <Button id="push/on" name={t("Turn on in this browser")} look="primary" effect="change" by="person" data-testid="push-on" disabled={!state && t("Loading …")} onPress={() => person(turnOn)} />}
            {on && <Button id="push/test" name={t("Send a test")} effect="change" by="person" data-testid="push-test" call="POST /api/push/test" onPress={() => person(test)} />}
          </div>
        )}
        {count && <Text id="push/count" name={t("Browsers")} quiet>{count}</Text>}
        {note && <Text id="push/said" name={t("Notifications in this browser")} value={note.text}><div className={note.ok ? "banner ok small" : "banner warn small"} role="status">{note.text}</div></Text>}
      </div>
    </Section>
  );
}

const KEY = "opstend.push-endpoint";

function remembered(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

function remember(endpoint: string | null) {
  try {
    if (endpoint) localStorage.setItem(KEY, endpoint);
    else localStorage.removeItem(KEY);
  } catch {
    // Private windows may refuse; the page then offers to turn it on again.
  }
}

function fromB64(text: string): Uint8Array<ArrayBuffer> {
  const raw = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/** A topic nobody guesses. */
const randomTopic = () => `opstend-${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => "abcdefghijklmnopqrstuvwxyz0123456789"[b % 36]).join("")}`;

/** A Standard Webhooks secret: "whsec_" and 24 random bytes in base64. */
function newSecret(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return "whsec_" + btoa(String.fromCharCode(...bytes));
}
