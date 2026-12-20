import { useEffect, useState } from "react";
import { api } from "../api";
import { useCan, useData, useT } from "../lib";

type Kind = "github" | "registry" | "docker-hub";
export type Source = { id: string; kind: Kind; enabled: boolean; follow?: boolean; owner: string; topic: string; images: string[]; has_token?: boolean };
type SourceList = { sources: Source[]; hosts: string[]; topic: string; label: string };

export function SourceSettings({ open = false }: { open?: boolean }) {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<SourceList>("/api/catalog/sources", []);
  const [sources, setSources] = useState<Source[] | null>(null);
  const [tokens, setTokens] = useState<Record<string, string>>({});
  const [clear, setClear] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  useEffect(() => { if (data) setSources(data.sources); }, [data]);
  if (!data || !sources) return null;

  function change(index: number, update: Partial<Source>) {
    setSources((all) => (all ?? []).map((s, i) => (i === index ? { ...s, ...update } : s)));
  }

  async function save() {
    setMessage("");
    try {
      await api.put("/api/catalog/sources", { sources, tokens, clear_tokens: clear });
      setTokens({});
      setClear([]);
      setMessage(t("Saved."));
      reload();
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  const kinds: Record<Kind, string> = { github: t("GitHub organisation"), registry: t("Container images"), "docker-hub": t("Docker Hub namespace") };
  const fresh = (kind: Kind): Source => ({ id: `${kind === "docker-hub" ? "hub" : kind}-${sources.length + 1}`, kind, enabled: true, follow: true, owner: "", topic: data.topic, images: [] });

  return (
    <details className="small" data-testid="catalog-sources" open={open || undefined}>
      <summary>{t("Sources ({count})", { count: sources.filter((s) => s.enabled).length })}</summary>
      <p className="muted">{t("GitHub: repositories with the topic, read at their latest release. Container images: the adapter their labels point at (label {label}, or integration/opstend/adapter.yaml in the commit they were built from). Docker Hub: every image of the namespace that points at an adapter.", { label: data.label })}</p>
      <p className="muted">{t("Looking connects to {hosts} and to the registries the images name. A GitHub token is optional: it raises GitHub's limit and is sent only to api.github.com.", { hosts: data.hosts.join(", ") })}</p>
      {sources.map((source, index) => (
        <fieldset key={index} className="stack source-box" disabled={!isAdmin}>
          <div className="row">
            <label className="row"><input type="checkbox" checked={source.enabled} onChange={(e) => change(index, { enabled: e.target.checked })} />{source.id}</label>
            <span className="muted">{kinds[source.kind]}</span>
            {isAdmin && <button type="button" className="btn small" onClick={() => setSources(sources.filter((_, i) => i !== index))}>{t("Remove")}</button>}
          </div>
          <label className="choice" data-testid="source-follow"><input type="checkbox" checked={source.follow !== false} onChange={(e) => change(index, { follow: e.target.checked })} />
            <span><b>{t("Follow new releases")}</b><span className="muted">{t("Approved services of this source are taken over in their new version by themselves; a version that may do more waits for an administrator.")}</span></span></label>
          {source.kind !== "registry" && (
            <label className="lbl">{source.kind === "github" ? t("Organisation or user") : t("Namespace")}
              <input className="field" value={source.owner} maxLength={39} onChange={(e) => change(index, { owner: e.target.value.trim() })} />
            </label>
          )}
          {source.kind === "github" && (
            <>
              <label className="lbl">{t("Topic")}<input className="field" value={source.topic} maxLength={50} onChange={(e) => change(index, { topic: e.target.value.trim() })} /></label>
              <label className="lbl">{source.has_token ? t("GitHub token (stored; enter a new one to replace it)") : t("GitHub token (optional)")}
                <input className="field" type="password" autoComplete="off" value={tokens[source.id] ?? ""} onChange={(e) => setTokens({ ...tokens, [source.id]: e.target.value })} />
              </label>
              {source.has_token && <label className="row"><input type="checkbox" checked={clear.includes(source.id)} onChange={(e) => setClear(e.target.checked ? [...clear, source.id] : clear.filter((x) => x !== source.id))} />{t("Remove the stored token")}</label>}
            </>
          )}
          {source.kind === "registry" && (
            <label className="lbl">{t("Image repositories, one per line (e.g. ghcr.io/owner/name)")}
              <textarea className="field" rows={3} value={source.images.join("\n")} onChange={(e) => change(index, { images: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
            </label>
          )}
        </fieldset>
      ))}
      {isAdmin && (
        <div className="row wrap">
          {(["github", "registry", "docker-hub"] as Kind[]).map((kind) => (
            <button key={kind} type="button" className="btn small" onClick={() => setSources([...sources, fresh(kind)])}>{t("Add: {kind}", { kind: kinds[kind] })}</button>
          ))}
          <button type="button" className="btn small primary" onClick={() => void save()}>{t("Save sources")}</button>
        </div>
      )}
      {message && <p className="small">{message}</p>}
    </details>
  );
}
