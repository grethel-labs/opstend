import { useEffect, useState } from "react";
import { api } from "../api";
import { Card, Loading } from "../components/ui";
import { useCan, useData, useLang, useT } from "../lib";

type Channel = { enabled: boolean; kind: "ntfy" | "webhook"; url: string; topic: string; language: string; app_url: string; has_token: boolean };

/** Where OpsTend tells your phone that it needs you. */
export function Notifications() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, error: loadError } = useData<Channel>(isAdmin ? "/api/notifications" : null, []);
  const [form, setForm] = useState<Channel | null>(null);
  const [token, setToken] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    if (data) setForm({ ...data, language: data.topic ? data.language : lang, app_url: data.app_url || window.location.origin });
  }, [data]);
  if (!isAdmin) return <div className="banner">{t("Only administrators can set up notifications.")}</div>;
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
    <Card title={t("Notifications on your phone")} sub={t("When something needs you or waits for your approval. Each is sent once, after it has lasted two minutes. Names of machines and applications are sent, never secrets or logs.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label className="chk"><input type="checkbox" name="notifications-enabled" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />{t("Send notifications")}</label>
        <label className="lbl">{t("Way")}
          <select className="field" name="notifications-kind" value={form.kind} onChange={(e) => set({ kind: e.target.value as Channel["kind"] })}>
            <option value="ntfy">{t("ntfy (app for Android and iOS)")}</option>
            <option value="webhook">{t("Webhook (your own service)")}</option>
          </select></label>
        <label className="lbl">{t("Server address")}<input className="field" name="notifications-url" value={form.url} onChange={(e) => set({ url: e.target.value })} placeholder={form.kind === "ntfy" ? "https://ntfy.sh" : "https://example.org/hook"} /></label>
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
        ) : (
          <label className="lbl">{t("Access token (if the server needs one)")}<input className="field" name="notifications-token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={form.has_token ? t("unchanged") : ""} /></label>
        )}
        <label className="lbl">{t("Language of the messages")}
          <select className="field" name="notifications-language" value={form.language} onChange={(e) => set({ language: e.target.value })}><option value="de">Deutsch</option><option value="en">English</option></select></label>
        <label className="lbl">{t("Address of this app, for the link in messages")}<input className="field" name="notifications-app-url" value={form.app_url} onChange={(e) => set({ app_url: e.target.value })} /></label>
        {note && <div className={note.ok ? "banner ok small" : "banner warn small"}>{note.text}</div>}
        <div className="row">
          <button className="btn primary">{t("Save")}</button>
          <button type="button" className="btn" onClick={() => save(async () => { await api.post("/api/notifications/test", {}); })}>{t("Save and send a test")}</button>
        </div>
      </form>
    </Card>
  );
}

/** A Standard Webhooks secret: "whsec_" and 24 random bytes in base64. */
function newSecret(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return "whsec_" + btoa(String.fromCharCode(...bytes));
}
