import { useEffect, useState } from "react";
import { api } from "../api";
import { Card, Loading } from "../components/ui";
import { useCan, useData, useLang, useT, useTn } from "../lib";

type Channel = {
  enabled: boolean; kind: "ntfy" | "webhook" | "email"; url: string; topic: string; language: string; app_url: string; has_token: boolean;
  smtp_host: string; smtp_port: number; smtp_security: "starttls" | "tls" | "none"; smtp_user: string; mail_from: string; mail_to: string;
  approve_links: boolean; approve_as: string;
};
type Account = { id: string; name: string; role: string };

/** Where OpsTend tells your phone that it needs you. */
export function Notifications() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, error: loadError } = useData<Channel>(isAdmin ? "/api/notifications" : null, []);
  const { data: accounts } = useData<Account[]>(isAdmin ? "/api/users" : null, []);
  const [form, setForm] = useState<Channel | null>(null);
  const [token, setToken] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    if (data) setForm({ ...data, language: data.topic ? data.language : lang, app_url: data.app_url || window.location.origin });
  }, [data]);
  if (!isAdmin) return <BrowserPush />;
  if (loadError) return <div className="banner warn">{loadError}</div>;
  if (!form) return <Loading />;
  const set = (change: Partial<Channel>) => setForm({ ...form, ...change });
  const suggest = () => set({ topic: `opstend-${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => "abcdefghijklmnopqrstuvwxyz0123456789"[b % 36]).join("")}` });

  async function save(then?: () => Promise<void>) {
    setNote(null);
    try {
      const { has_token: _, ...channel } = form!;
      const saved = await api.put<Channel>("/api/notifications", { ...channel, token: token || null });
      setForm(saved);
      setToken("");
      await then?.();
      setNote({ ok: true, text: then ? t("Test message sent. Check your phone.") : t("Saved") });
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }

  return (
    <>
    <Card title={t("Notifications on your phone")} sub={t("When something needs you or waits for your approval. Each is sent once, after it has lasted two minutes. Names of machines and applications are sent, never secrets or logs.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label className="chk"><input type="checkbox" name="notifications-enabled" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />{t("Send notifications")}</label>
        <label className="lbl">{t("Way")}
          <select className="field" name="notifications-kind" value={form.kind} onChange={(e) => set({ kind: e.target.value as Channel["kind"] })}>
            <option value="ntfy">{t("ntfy (app for Android and iOS)")}</option>
            <option value="email">{t("E-mail")}</option>
            <option value="webhook">{t("Webhook (your own service)")}</option>
          </select></label>
        {form.kind === "email" ? (
          <>
            <div className="row">
              <label className="lbl" style={{ flex: 3 }}>{t("Mail server")}<input className="field" name="notifications-smtp-host" value={form.smtp_host} onChange={(e) => set({ smtp_host: e.target.value })} placeholder="smtp.example.org" /></label>
              <label className="lbl" style={{ flex: 1 }}>{t("Port")}<input className="field" name="notifications-smtp-port" type="number" value={form.smtp_port} onChange={(e) => set({ smtp_port: Number(e.target.value) })} /></label>
            </div>
            <label className="lbl">{t("Encryption")}
              <select className="field" name="notifications-smtp-security" value={form.smtp_security} onChange={(e) => { const v = e.target.value as Channel["smtp_security"]; set({ smtp_security: v, smtp_port: v === "tls" ? 465 : v === "starttls" ? 587 : 25 }); }}>
                <option value="starttls">{t("STARTTLS (port 587)")}</option>
                <option value="tls">{t("TLS (port 465)")}</option>
                <option value="none">{t("None (only for a mail server on your own network)")}</option>
              </select></label>
            {form.smtp_security === "none" && <div className="banner warn small">{t("Without encryption, the password and the messages travel readable. Use this only for a mail server on this machine or your own network.")}</div>}
            <label className="lbl">{t("User name (if the server needs one)")}<input className="field" name="notifications-smtp-user" autoComplete="off" value={form.smtp_user} onChange={(e) => set({ smtp_user: e.target.value })} /></label>
            <label className="lbl">{t("Password")}<input className="field" name="notifications-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={form.has_token ? t("unchanged") : ""} /></label>
            <label className="lbl">{t("Sender")}<input className="field" name="notifications-mail-from" type="email" value={form.mail_from} onChange={(e) => set({ mail_from: e.target.value })} placeholder="opstend@example.org" /></label>
            <label className="lbl">{t("Recipients")}<span className="help">{t("Separate several addresses with commas.")}</span><input className="field" name="notifications-mail-to" value={form.mail_to} onChange={(e) => set({ mail_to: e.target.value })} placeholder="ada@example.org, bob@example.org" /></label>
          </>
        ) : (
        <label className="lbl">{t("Server address")}<input className="field" name="notifications-url" value={form.url} onChange={(e) => set({ url: e.target.value })} placeholder={form.kind === "ntfy" ? "https://ntfy.sh" : "https://example.org/hook"} /></label>
        )}
        {form.kind === "ntfy" && (
          <>
            <label className="lbl">{t("Topic")}<span className="help">{t("On a public server anyone who knows the topic can read the messages: use a long random one, your own server, or a server with access control.")}</span>
              <div className="row"><input className="field" name="notifications-topic" style={{ flex: 1 }} value={form.topic} onChange={(e) => set({ topic: e.target.value })} /><button type="button" className="btn" onClick={suggest}>{t("Make a random one")}</button></div></label>
            <p className="small muted">{t("In the ntfy app: add a subscription with this topic and, if it is not ntfy.sh, the server address.")}</p>
          </>
        )}
        {form.kind === "webhook" ? (
          <label className="lbl">{t("Signing secret")}<span className="help">{t("Messages are signed as the Standard Webhooks specification describes (webhook-id, webhook-timestamp, webhook-signature), so your service can check that they come from OpsTend. Its libraries take this secret as it is.")}</span>
            <div className="row">
              <input className="field" name="notifications-token" style={{ flex: 1 }} type={token.startsWith("whsec_") ? "text" : "password"} autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={form.has_token ? t("unchanged") : ""} />
              <button type="button" className="btn" onClick={() => setToken(newSecret())}>{t("Make one")}</button>
            </div>
            {token.startsWith("whsec_") && <span className="help">{t("Copy it into your service now; after saving it is not shown again.")}</span>}
          </label>
        ) : form.kind === "email" ? null : (
          <label className="lbl">{t("Access token (if the server needs one)")}<input className="field" name="notifications-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={form.has_token ? t("unchanged") : ""} /></label>
        )}
        <label className="lbl">{t("Language of the messages")}
          <select className="field" name="notifications-language" value={form.language} onChange={(e) => set({ language: e.target.value })}><option value="de">Deutsch</option><option value="en">English</option></select></label>
        <label className="lbl">{t("Address of this app, for the link in messages")}<input className="field" name="notifications-app-url" value={form.app_url} onChange={(e) => set({ app_url: e.target.value })} /></label>
        <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
          <label className="chk"><input type="checkbox" name="notifications-approve-links" checked={form.approve_links} onChange={(e) => set({ approve_links: e.target.checked, approve_as: form.approve_as || (accounts ?? []).find((a) => a.role !== "viewer")?.id || "" })} />{t("Approve from the notification")}</label>
          <span className="help">{t("A change that waits for approval comes with a link. It shows the change; one press approves or rejects it, once, within four hours. Changes that need an administrator are never approved this way. Turning this off makes every link sent so far invalid.")}</span>
          {form.approve_links && (
            <>
              <label className="lbl">{t("Links approve as")}<span className="help">{t("Whoever holds the message can approve as this account. Browser notifications approve as the person who turned them on.")}</span>
                <select className="field" name="notifications-approve-as" value={form.approve_as} onChange={(e) => set({ approve_as: e.target.value })}>
                  {(accounts ?? []).filter((a) => a.role !== "viewer").map((a) => <option key={a.id} value={a.id}>{a.name} ({a.role === "admin" ? t("Administrator") : t("Operator")})</option>)}
                </select></label>
              {form.kind === "ntfy" && <div className="banner warn small">{t("On a public ntfy server, everybody who knows the topic sees the links. Use your own server or one with access control.")}</div>}
            </>
          )}
        </fieldset>
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <div className="row">
          <button className="btn primary">{t("Save")}</button>
          <button type="button" className="btn" onClick={() => save(async () => { await api.post("/api/notifications/test", {}); })}>{t("Save and send a test")}</button>
        </div>
      </form>
    </Card>
    <BrowserPush />
    </>
  );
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
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }

  async function turnOff() {
    setNote(null);
    const sub = await (await navigator.serviceWorker.ready).pushManager.getSubscription().catch(() => null);
    const endpoint = sub?.endpoint ?? own;
    if (endpoint) await api.post("/api/push/unsubscribe", { endpoint, keys: {} });
    await sub?.unsubscribe().catch(() => undefined);
    remember(null);
    setOwn(null);
    setState(await api.get<PushState>("/api/push"));
  }

  async function test() {
    setNote(null);
    try {
      await api.post("/api/push/test", {});
      setNote({ ok: true, text: t("Test message sent. Check your phone.") });
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }

  return (
    <Card title={t("Notifications in this browser")} sub={t("On this phone or computer, without an extra app. The message is encrypted for this browser; its push service cannot read it.")}>
      <div className="stack">
        {!supported ? (
          <div className="banner small">{t("This browser cannot receive notifications here. It needs a trusted HTTPS address; on iPhone and iPad, add OpsTend to the home screen first.")}</div>
        ) : (
          <div className="row">
            {on ? <button className="btn" name="push-off" onClick={turnOff}>{t("Turn off in this browser")}</button>
              : <button className="btn primary" name="push-on" onClick={turnOn} disabled={!state}>{t("Turn on in this browser")}</button>}
            {on && <button className="btn" name="push-test" onClick={test}>{t("Send a test")}</button>}
          </div>
        )}
        {state && state.endpoints.length > 0 && <p className="small muted">{tn("{count} of your browsers receives notifications.", "{count} of your browsers receive notifications.", state.endpoints.length)}</p>}
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
      </div>
    </Card>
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

/** A Standard Webhooks secret: "whsec_" and 24 random bytes in base64. */
function newSecret(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return "whsec_" + btoa(String.fromCharCode(...bytes));
}
