import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Loading } from "../components/Loading";
import { NameNotice } from "../components/NameAccess";
import { Button, Field, Section, State, Table, Text, type ActionResult } from "../elements";
import { useData, useLang, useT, when } from "../lib";

type Key = { id: string; person: string; name: string; created: string | null; last_used: string | null; requests_today: number | null };
type Page = { person: string | null; admin: boolean; gateway: string | null; address: string | null; keys: Key[]; problem: string | null; blocked?: boolean };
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
  if (loadError) return <Text id="keys/not-loaded" name={t("Problem")} value={loadError}><div className="banner warn" role="alert">{loadError}</div></Text>;
  if (!data) return <Loading />;
  const address = data.address ?? "https://ai.<domain>/v1";
  const about = t("Keys for programs that use the fleet's AI models (apps, coding tools, Home Assistant). They reach the local models only and work as long as you are in the group ai of the Directory.");

  async function create(): Promise<ActionResult> {
    setError(null);
    try {
      setMade(await api.post<Made>("/api/ai-keys", { name: name.trim() }));
      setName("");
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  async function revoke(id: string): Promise<ActionResult> {
    setError(null);
    try {
      await api.del(`/api/ai-keys/${encodeURIComponent(id)}`);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  const date = (value: string | null) => (value ? when(value, lang) : t("never"));
  const example = made && `curl ${address}/chat/completions -H "Authorization: Bearer ${made.key}" -H "Content-Type: application/json" -d '{"model": "<model>", "messages": [{"role": "user", "content": "Hello"}]}'`;
  const columns = [
    ...(everyone ? [{ key: "person", name: t("Person"), cell: (k: Key) => k.person }] : []),
    { key: "name", name: t("Name"), cell: (k: Key) => <b>{k.name}</b> },
    { key: "made", name: t("Made"), cell: (k: Key) => date(k.created) },
    { key: "used", name: t("Last used"), cell: (k: Key) => date(k.last_used) },
    { key: "requests", name: t("Requests today"), numbers: true, cell: (k: Key) => k.requests_today ?? 0 },
    { key: "revoke", name: t("Revoke"), cell: (k: Key) => <Button id={`keys/list/${encodeURIComponent(k.id)}/revoke`} name={t("Revoke")} look="danger" small effect="change" by="person" call="DELETE /api/ai-keys/{}" onPress={() => revoke(k.id)} /> },
  ];

  return (
    <div className="settings-keys">
      <div className="page-head"><div><h1>{t("My API keys")}</h1>
        <Text id="keys/about" name={t("My API keys")} value={about} quiet>{about}</Text>
      </div></div>
      <NameNotice />
      {data.problem && <Text id="keys/problem" name={t("Problem")} value={data.problem}><div className="banner warn" role="alert">{data.problem}</div></Text>}
      {error && <Text id="keys/why" name={t("Why nothing changed")} value={error}><div className="banner warn" role="alert">{error}</div></Text>}
      {made && (
        <Section id="keys/made" name={t("Your new key")} sub={t("Copy it now: it is shown only this once. OpsTend does not keep it.")}>
          <div data-zorec-private="">
            <Copy value={made.key} label={t("API key")} block />
            <p className="muted small">{t("Use it with any OpenAI-compatible program: address {address}, the key as the API key.", { address })}</p>
            <Copy value={example!} label={t("Example")} block />
          </div>
          <Button id="keys/made/done" name={t("Done")} effect="look" onPress={() => setMade(null)} />
        </Section>
      )}
      {data.blocked && !everyone ? null : data.person === null && !everyone ? (
        <Section id="keys/none" name={t("No keys for this account")}>
          <Text id="keys/none/why" name={t("No keys for this account")} quiet>{t("API keys are for people from the Directory. Sign in with your Directory account to make one.")}</Text>
        </Section>
      ) : !everyone && (
        <Section id="keys/new" name={t("New key")}>
          <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void create(); }}>
            <Field id="keys/new/name" name={t("Name")} field="key-name" maxLength={60} value={name} onChange={setName} placeholder="Home Assistant" />
            <div className="row">
              <Button id="keys/new/make" name={t("Make key")} look="primary" effect="change" by="person" call="POST /api/ai-keys" submit
                disabled={!data.gateway ? t("The AI gateway is not running.") : !name.trim() && t("Give it a name.")} onPress={create} />
            </div>
          </form>
        </Section>
      )}
      <Section id="keys/all" name={everyone ? t("Everyone's keys") : t("Your keys")} flush
        action={data.admin ? <Button id="keys/all/everyone" name={everyone ? t("Show mine") : t("Show everyone's")} look="quiet" small effect="look" onPress={() => setEveryone((x) => !x)} /> : undefined}>
        <Table id="keys/list" name={everyone ? t("Everyone's keys") : t("Your keys")} items={data.keys} idOf={(k) => encodeURIComponent(k.id)} nameOf={(k) => k.name}
          columns={columns} empty={t("No API keys yet.")} />
      </Section>
      {data.admin && data.gateway && <Publication />}
    </div>
  );
}

/** Administrators: publish the gateway's port for API keys on the public entry. */
function Publication() {
  const t = useT();
  const { data, reload } = useData<Published>("/api/ai-keys/publication", []);
  const [hostname, setHostname] = useState("");
  const [result, setResult] = useState<string | null>(null);
  if (!data) return null;
  const outside = t("Reach from outside");
  if (!data.port) return <Section id="keys/outside" name={outside}><Text id="keys/outside/why" name={outside} quiet>{t("This version of the AI gateway has no port for API keys. Update it first.")}</Text></Section>;
  async function publish(): Promise<ActionResult> {
    setResult(null);
    try {
      const job = await api.post<{ id: string }>("/api/publications", { kind: "workload", workload: data!.workload, service: data!.service, port: data!.port, hostname: hostname.trim(), upstream_https: true, sign_in: { mode: "none" } });
      setResult(t("A job waits for your approval under Jobs and log."));
      window.location.hash = `#/jobs/${job.id}`;
      reload();
      return { ok: true, job: job.id };
    } catch (e) {
      const reason = (e as Error).message;
      setResult(reason);
      return { ok: false, reason };
    }
  }
  return (
    <Section id="keys/outside" name={outside} sub={t("Publishes only the gateway's port for API keys on the public entry: without a sign-in page, because programs cannot sign in there; the gateway checks every key itself.")}>
      {data.publications.map((p) => <Text key={p.id} id={`keys/outside/${p.id}`} name={p.hostname} value={p.state}><p><b>{p.hostname}</b> <State tone="plain">{p.state}</State></p></Text>)}
      <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void publish(); }}>
        <Field id="keys/outside/name" name={t("Name")} field="ai-hostname" value={hostname} onChange={setHostname} placeholder="ai.example.org" />
        <div className="row">
          <Button id="keys/outside/publish" name={t("Publish")} effect="change" call="POST /api/publications" submit disabled={!hostname.trim() && t("Give a name.")} onPress={publish} />
        </div>
      </form>
      {result && <Text id="keys/outside/result" name={outside} value={result} quiet>{result}</Text>}
    </Section>
  );
}
