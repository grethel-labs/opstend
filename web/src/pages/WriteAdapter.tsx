import { useEffect, useState } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { Button, Choice, Field, Link, Section, Text, type ActionResult } from "../elements";
import { useCan, useData, useRoute, useT } from "../lib";
import { Flow } from "../look/drawings";
import "./ai.css";

type Entry = { id: string; name: string };

/** Write an adapter yourself: the same rules as for a model's draft, sandbox first. */
export function WriteAdapter() {
  const t = useT();
  const canAct = useCan("operator");
  const { params } = useRoute();
  const from = params.get("from");
  const { data: catalog } = useData<Entry[]>("/api/catalog", []);
  const [text, setText] = useState<string | null>(null);
  const [result, setResult] = useState<{ saved: string | null; problems: string[]; pending?: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = (path: string) => api.get<{ adapter_yaml: string }>(path).then(
    (r) => { setText(r.adapter_yaml); setResult(null); setError(null); },
    (e) => setError(String(e.message ?? e)),
  );
  useEffect(() => {
    load(from ? `/api/catalog/${encodeURIComponent(from)}/yaml` : "/api/catalog-template");
  }, [from]);

  async function save(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      setResult(await api.post("/api/catalog/import", { adapter_yaml: text }));
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setResult(null);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  if (text === null && !error) return <Loading />;
  // Where the adapter stands: written here, then tried in the sandbox once it is saved.
  const here = { state: { tone: "info" as const, word: t("You are here") } };
  const way = [
    { key: "write", name: t("Write"), ...(result?.saved ? {} : here) },
    { key: "sandbox", name: t("Sandbox"), ...(result?.saved ? here : {}) },
    { key: "approval", name: t("Approval") },
    { key: "operation", name: t("Operation") },
  ];
  return (
    <>
      <div className="page-head">
        <div className="ai-head">
          <div className="eyebrow"><Link id="write-adapter/applications" name={t("Applications")} to="/apps" /></div>
          <h1>{t("Write an adapter")}</h1>
          <p className="muted">{t("Describe how the software runs. OpsTend checks it, you try it in a sealed sandbox, and an administrator approves it for operation.")}</p>
        </div>
        <Link id="write-adapter/reference" name={t("Every field explained")} look="plain" href="https://grethel-labs.github.io/opstend/reference/adapter.html" />
      </div>
      <Section id="write-adapter/way" name={t("The way of an adapter")}>
        <Flow label={t("The way of an adapter: write it, try it in a sandbox, have it approved, then it runs in operation.")} stages={way.map((stage) => ({ things: [stage] }))} />
      </Section>
      <Section id="write-adapter/form" name={t("Adapter (YAML)")} title={false}>
        <div className="stack">
          <Choice id="write-adapter/form/start" name={t("Start from")} field="adapter-start" effect="look" value={from ?? ""}
            onChange={(v) => { window.location.hash = v ? `/apps/write?from=${encodeURIComponent(v)}` : "/apps/write"; }}
            options={[{ value: "", name: t("The commented example") }, ...(catalog ?? []).map((a) => ({ value: a.id, name: a.name }))]} />
          <Field id="write-adapter/form/yaml" name={t("Adapter (YAML)")} field="adapter-yaml" lines={24} mono spellCheck={false} value={text ?? ""} onChange={(v) => { setText(v); setResult(null); }} />
          <div className="row">
            <Button id="write-adapter/form/save" name={t("Check and save")} look="primary" icon="check" effect="change" by="person" call="POST /api/catalog/import" busy={busy}
              disabled={!canAct ? t("Only an operator or an administrator can do this.") : !text?.trim() && t("Give a text.")} onPress={save} />
          </div>
          {error && <div className="banner warn" role="alert">{error}</div>}
          {result && result.problems.length > 0 && (
            <Text id="write-adapter/form/problems" name={t("Not saved yet. Fix these points:")} value={result.problems.join(" ")}>
              <div className="banner warn">
                <div><b>{t("Not saved yet. Fix these points:")}</b><ul>{result.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
              </div>
            </Text>
          )}
          {result?.saved && !result.pending && (
            <Text id="write-adapter/form/saved" name={t("Saved as a draft.")} value={t("It runs in sandboxes only until its checks passed and it was approved.")}>
              <div className="banner info">
                <span><b>{t("Saved as a draft.")}</b> {t("It runs in sandboxes only until its checks passed and it was approved.")}{" "}
                  <Link id="write-adapter/form/sandbox" name={t("Try it in a sandbox")} look="primary" small to={`/apps/install/${result.saved}`} /></span>
              </div>
            </Text>
          )}
          {result?.saved && result.pending && (
            <Text id="write-adapter/form/saved" name={t("Saved as version {version}, beside the approved one.", { version: result.pending })} value={t("Applications keep the approved version until this one passed its sandbox, was approved, and they are updated.")}>
              <div className="banner info">
                <span><b>{t("Saved as version {version}, beside the approved one.", { version: result.pending })}</b> {t("Applications keep the approved version until this one passed its sandbox, was approved, and they are updated.")}{" "}
                  <Link id="write-adapter/form/sandbox" name={t("Try it in a sandbox")} look="primary" small to={`/apps/install/${result.saved}?pending=1`} /></span>
              </div>
            </Text>
          )}
        </div>
      </Section>
    </>
  );
}
