import { useEffect, useState } from "react";
import { api } from "../api";
import { Button, Field, SaveBand, Switch, type ActionResult } from "../elements";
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
  const [problem, setProblem] = useState("");
  useEffect(() => { if (data) setSources(data.sources); }, [data]);
  if (!data || !sources) return null;

  const change = (id: string, update: Partial<Source>) => {
    setMessage("");
    setSources((all) => (all ?? []).map((s) => (s.id === id ? { ...s, ...update } : s)));
  };
  const changed = (JSON.stringify(sources) !== JSON.stringify(data.sources) ? 1 : 0)
    + Object.values(tokens).filter(Boolean).length + clear.length;
  const discard = () => { setSources(data.sources); setTokens({}); setClear([]); setProblem(""); };

  async function save(): Promise<ActionResult> {
    setMessage("");
    setProblem("");
    try {
      await api.put("/api/catalog/sources", { sources, tokens, clear_tokens: clear });
      setTokens({});
      setClear([]);
      setMessage(t("Saved."));
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setProblem(reason);
      return { ok: false, reason };
    }
  }

  const kinds: Record<Kind, string> = { github: t("GitHub organisation"), registry: t("Container images"), "docker-hub": t("Docker Hub namespace") };
  // A new source gets the first number nobody has, so that no two share an id.
  const fresh = (kind: Kind): Source => {
    const prefix = kind === "docker-hub" ? "hub" : kind;
    let n = 1;
    while (sources.some((s) => s.id === `${prefix}-${n}`)) n++;
    return { id: `${prefix}-${n}`, kind, enabled: true, follow: true, owner: "", topic: data.topic, images: [] };
  };
  const off = !isAdmin && t("Only administrators can change this.");

  return (
    <details className="small" data-testid="catalog-sources" open={open || undefined}>
      <summary>{t("Sources ({count})", { count: sources.filter((s) => s.enabled).length })}</summary>
      <p className="muted">{t("GitHub: repositories with the topic, read at their latest release. Container images: the adapter their labels point at (label {label}, or integration/opstend/adapter.yaml in the commit they were built from). Docker Hub: every image of the namespace that points at an adapter.", { label: data.label })}</p>
      <p className="muted">{t("Looking connects to {hosts} and to the registries the images name. A GitHub token is optional: it raises GitHub's limit and is sent only to api.github.com.", { hosts: data.hosts.join(", ") })}</p>
      {sources.map((source) => {
        const base = `sources/${source.id}`;
        return (
          <fieldset key={source.id} className="stack source-box">
            <div className="row">
              <Switch id={`${base}/enabled`} name={source.id} on={source.enabled} disabled={off} onChange={(enabled) => change(source.id, { enabled })} />
              <span className="muted">{kinds[source.kind]}</span>
              {isAdmin && <Button id={`${base}/remove`} name={t("Remove")} small effect="draft" onPress={async () => { setSources(sources.filter((s) => s.id !== source.id)); return { ok: true }; }} />}
            </div>
            <Switch id={`${base}/follow`} name={t("Follow new releases")} data-testid="source-follow" on={source.follow !== false} disabled={off} onChange={(follow) => change(source.id, { follow })}>
              <span className="follow-words"><b>{t("Follow new releases")}</b><span className="muted small">{t("Approved services of this source are taken over in their new version by themselves; a version that may do more waits for an administrator.")}</span></span>
            </Switch>
            {source.kind !== "registry" && (
              <Field id={`${base}/owner`} name={source.kind === "github" ? t("Organisation or user") : t("Namespace")} value={source.owner} disabled={off} maxLength={39}
                onChange={(owner) => change(source.id, { owner: owner.trim() })} />
            )}
            {source.kind === "github" && (
              <>
                <Field id={`${base}/topic`} name={t("Topic")} value={source.topic} disabled={off} maxLength={50} onChange={(topic) => change(source.id, { topic: topic.trim() })} />
                <Field id={`${base}/token`} name={source.has_token ? t("GitHub token (stored; enter a new one to replace it)") : t("GitHub token (optional)")} type="password" autoComplete="off" disabled={off}
                  value={tokens[source.id] ?? ""} onChange={(value) => setTokens({ ...tokens, [source.id]: value })} />
                {source.has_token && <Switch id={`${base}/clear-token`} name={t("Remove the stored token")} on={clear.includes(source.id)} disabled={off}
                  onChange={(yes) => setClear(yes ? [...clear, source.id] : clear.filter((x) => x !== source.id))} />}
              </>
            )}
            {source.kind === "registry" && (
              <Field id={`${base}/images`} name={t("Image repositories, one per line (e.g. ghcr.io/owner/name)")} lines={3} value={source.images.join("\n")} disabled={off}
                onChange={(images) => change(source.id, { images: images.split("\n").map((x) => x.trim()).filter(Boolean) })} />
            )}
          </fieldset>
        );
      })}
      {isAdmin && (
        <div className="row wrap">
          {(["github", "registry", "docker-hub"] as Kind[]).map((kind) => (
            <Button key={kind} id={`sources/add-${kind}`} name={t("Add: {kind}", { kind: kinds[kind] })} small effect="draft"
              onPress={async () => { setSources([...sources, fresh(kind)]); return { ok: true }; }} />
          ))}
        </div>
      )}
      {message && changed === 0 && <p className="small" role="status">{message}</p>}
      <SaveBand id="sources/band" changes={changed} save={t("Save sources")} onSave={save} onDiscard={discard}
        status={problem && changed > 0 ? <span className="banner warn small">{problem}</span> : undefined} />
    </details>
  );
}
