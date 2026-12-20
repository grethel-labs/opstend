import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Card, Empty, Loading } from "../components/ui";
import { useData, useLang, useT, when } from "../lib";

type Key = { id: string; person: string; name: string; created: string | null; last_used: string | null; requests_today: number | null };
type Page = { person: string | null; admin: boolean; gateway: string | null; address: string | null; keys: Key[]; problem: string | null };
type Made = Key & { key: string };
type Published = { workload: string | null; service: string | null; port: number | null; publications: { id: string; hostname: string; state: string }[] };

/** People's own API keys for the fleet's AI models; administrators also see everyone's. */
export function AiKeys() {
  const t = useT();
  const lang = useLang();
  const [everyone, setEveryone] = useState(false);
  const { data, reload, error: loadError } = useData<Page>(`/api/ai-keys${everyone ? "?all=true" : ""}`, []);
  const [name, setName] = useState("");
  const [made, setMade] = useState<Made | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (loadError) return <div className="banner warn" role="alert">{loadError}</div>;
  if (!data) return <Loading />;
  const address = data.address ?? "https://ai.<domain>/v1";

  async function create() {
    setError(null);
    try {
      setMade(await api.post<Made>("/api/ai-keys", { name: name.trim() }));
      setName("");
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const revoke = (id: string) => { setError(null); api.del(`/api/ai-keys/${encodeURIComponent(id)}`).then(reload, (e) => setError(String(e.message))); };
  const date = (value: string | null) => (value ? when(value, lang) : t("never"));

  return (
    <>
      <div className="page-head"><div><h1>{t("My API keys")}</h1>
        <p className="muted">{t("Keys for programs that use the fleet's AI models (apps, coding tools, Home Assistant). They reach the local models only and work as long as you are in the group ai of the Directory.")}</p>
      </div></div>
      {data.problem && <div className="banner warn" role="alert">{data.problem}</div>}
      {error && <div className="banner warn" role="alert">{error}</div>}
      {made && (
        <Card title={t("Your new key")} sub={t("Copy it now: it is shown only this once. OpsTend does not keep it.")}>
          <Copy value={made.key} label={t("API key")} block />
          <p className="muted small">{t("Use it with any OpenAI-compatible program: address {address}, the key as the API key.", { address })}</p>
          <Copy value={`curl ${address}/chat/completions -H "Authorization: Bearer ${made.key}" -H "Content-Type: application/json" -d '{"model": "<model>", "messages": [{"role": "user", "content": "Hello"}]}'`} label={t("Example")} block />
          <button className="btn" onClick={() => setMade(null)}>{t("Done")}</button>
        </Card>
      )}
      {data.person === null && !everyone ? (
        <Card title={t("No keys for this account")}>
          <p className="muted">{t("API keys are for people from the Directory. Sign in with your Directory account to make one.")}</p>
        </Card>
      ) : !everyone && (
        <Card title={t("New key")}>
          <form className="row wrap" onSubmit={(e) => { e.preventDefault(); create(); }}>
            <label className="lbl" style={{ flex: 1, minWidth: 180 }}>{t("Name")}<input className="field" name="key-name" maxLength={60} value={name} onChange={(e) => setName(e.target.value)} placeholder="Home Assistant" /></label>
            <button className="btn primary" disabled={!name.trim() || !data.gateway}>{t("Make key")}</button>
          </form>
        </Card>
      )}
      <Card title={everyone ? t("Everyone's keys") : t("Your keys")} action={data.admin ? <button className="btn small ghost" onClick={() => setEveryone((x) => !x)}>{everyone ? t("Show mine") : t("Show everyone's")}</button> : undefined} flush>
        {data.keys.length === 0 ? <Empty>{t("No API keys yet.")}</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr>{everyone && <th>{t("Person")}</th>}<th>{t("Name")}</th><th>{t("Made")}</th><th>{t("Last used")}</th><th>{t("Requests today")}</th><th /></tr></thead>
            <tbody>{data.keys.map((k) => (
              <tr key={k.id}>
                {everyone && <td>{k.person}</td>}
                <td><b>{k.name}</b></td><td>{date(k.created)}</td><td>{date(k.last_used)}</td><td>{k.requests_today ?? 0}</td>
                <td><button className="btn small danger" onClick={() => revoke(k.id)}>{t("Revoke")}</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      {data.admin && data.gateway && <Publication />}
    </>
  );
}

/** Administrators: publish the gateway's port for API keys on the public entry. */
function Publication() {
  const t = useT();
  const { data, reload } = useData<Published>("/api/ai-keys/publication", []);
  const [hostname, setHostname] = useState("");
  const [result, setResult] = useState<string | null>(null);
  if (!data) return null;
  if (!data.port) return <Card title={t("Reach from outside")}><p className="muted">{t("This version of the AI gateway has no port for API keys. Update it first.")}</p></Card>;
  async function publish() {
    setResult(null);
    try {
      const job = await api.post<{ id: string }>("/api/publications", { kind: "workload", workload: data!.workload, service: data!.service, port: data!.port, hostname: hostname.trim(), upstream_https: true, sign_in: { mode: "none" } });
      setResult(t("A job waits for your approval under Jobs and log."));
      window.location.hash = `#/jobs/${job.id}`;
      reload();
    } catch (e) {
      setResult(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Reach from outside")} sub={t("Publishes only the gateway's port for API keys on the public entry: without a sign-in page, because programs cannot sign in there; the gateway checks every key itself.")}>
      {data.publications.map((p) => <p key={p.id}><b>{p.hostname}</b> <span className="pill plain">{p.state}</span></p>)}
      <form className="row wrap" onSubmit={(e) => { e.preventDefault(); publish(); }}>
        <label className="lbl" style={{ flex: 1, minWidth: 180 }}>{t("Name")}<input className="field" name="ai-hostname" value={hostname} onChange={(e) => setHostname(e.target.value)} placeholder="ai.example.org" /></label>
        <button className="btn" disabled={!hostname.trim()}>{t("Publish")}</button>
      </form>
      {result && <p className="muted">{result}</p>}
    </Card>
  );
}
