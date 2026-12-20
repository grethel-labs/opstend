import { useEffect, useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { Card, Loading } from "../components/ui";
import { href, useCan, useData, useRoute, useT } from "../lib";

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

  async function save() {
    setBusy(true);
    setError(null);
    try {
      setResult(await api.post("/api/catalog/import", { adapter_yaml: text }));
    } catch (e) {
      setResult(null);
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  if (text === null && !error) return <Loading />;
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/apps")}>{t("Applications")}</a></div>
          <h1>{t("Write an adapter")}</h1>
          <p className="muted">{t("Describe how the software runs. OpsTend checks it, you try it in a sealed sandbox, and an administrator approves it for operation.")}</p>
        </div>
        <a className="btn" href="https://grethel-labs.github.io/opstend/reference/adapter.html" target="_blank" rel="noreferrer">{t("Every field explained")}</a>
      </div>
      <Card>
        <div className="stack">
          <label className="lbl">{t("Start from")}
            <select className="field" name="adapter-start" value={from ?? ""} onChange={(e) => { window.location.hash = e.target.value ? `/apps/write?from=${encodeURIComponent(e.target.value)}` : "/apps/write"; }}>
              <option value="">{t("The commented example")}</option>
              {(catalog ?? []).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </label>
          <label className="lbl">{t("Adapter (YAML)")}
            <textarea className="field mono code" name="adapter-yaml" rows={24} spellCheck={false} value={text ?? ""} onChange={(e) => { setText(e.target.value); setResult(null); }} />
          </label>
          <div className="row">
            <button className="btn primary" disabled={!canAct || busy || !text?.trim()} onClick={save}><Icon name="check" />{t("Check and save")}</button>
          </div>
          {error && <div className="banner warn">{error}</div>}
          {result && result.problems.length > 0 && (
            <div className="banner warn" data-zorec="adapter-problems">
              <div><b>{t("Not saved yet. Fix these points:")}</b><ul>{result.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
            </div>
          )}
          {result?.saved && !result.pending && (
            <div className="banner info" data-zorec="adapter-saved">
              <span><b>{t("Saved as a draft.")}</b> {t("It runs in sandboxes only until its checks passed and it was approved.")}{" "}
                <a className="btn small primary" href={href(`/apps/install/${result.saved}`)}>{t("Try it in a sandbox")}</a></span>
            </div>
          )}
          {result?.saved && result.pending && (
            <div className="banner info" data-zorec="adapter-saved">
              <span><b>{t("Saved as version {version}, beside the approved one.", { version: result.pending })}</b> {t("Applications keep the approved version until this one passed its sandbox, was approved, and they are updated.")}{" "}
                <a className="btn small primary" href={href(`/apps/install/${result.saved}?pending=1`)}>{t("Try it in a sandbox")}</a></span>
            </div>
          )}
        </div>
      </Card>
    </>
  );
}
