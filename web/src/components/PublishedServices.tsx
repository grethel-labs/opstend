import { useEffect, useState } from "react";
import { api } from "../api";
import { href, useCan, useData, useLang, useT, when } from "../lib";
import { Card, Empty } from "./ui";

type Kind = "github" | "registry" | "docker-hub";
export type Source = { id: string; kind: Kind; enabled: boolean; follow?: boolean; owner: string; topic: string; images: string[]; has_token?: boolean };
type SourceList = { sources: Source[]; hosts: string[]; topic: string; label: string };
type Signature = "verified" | "unsigned" | "failed" | "not_checked";
type ImageCheck = { service: string; image: string; pinned: string | null; signature: Signature; signer: string; detail: string };
type Note = { text: string };
export type FoundService = {
  key: string; source: string; kind: Kind; adapter: string; name: string; version: string; description: string;
  provides: string[]; repository: string | null; release: string | null; file: string; file_url: string; sha256: string;
  images: ImageCheck[]; problems: Note[]; notes: Note[]; builtin_version: string | null; newer: boolean;
  in_catalog: { id: string; status: string; pending?: boolean } | null;
};
export type Published = { checked_at: string | null; found: FoundService[]; gaps: { source: string; subject: string; text: string }[]; looking: boolean; enabled: boolean };

const SIGNATURE_PILL: Record<Signature, string> = { verified: "ok", unsigned: "warn", failed: "bad", not_checked: "" };

/** Services that projects publish for OpsTend, found in the sources a person chose. They are
 * shown apart from the built-in catalog; taking one makes a draft that runs in sandboxes only. */
export function PublishedServices({ onTaken }: { onTaken: () => void }) {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const { data, reload } = useData<Published>("/api/catalog/published", []);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  // While a look runs on the server, ask again every two seconds.
  useEffect(() => {
    if (!data?.looking) return;
    const timer = window.setTimeout(reload, 2000);
    return () => window.clearTimeout(timer);
  }, [data, reload]);

  async function look() {
    setError("");
    try {
      await api.post("/api/catalog/published/look");
      reload();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function take(item: FoundService) {
    setBusy(item.key);
    setError("");
    try {
      await api.post("/api/catalog/published/take", { key: item.key });
      reload();
      onTaken();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  const signatureText: Record<Signature, string> = {
    verified: t("Signature verified"), unsigned: t("Not signed"), failed: t("Signature does not verify"), not_checked: t("Signature not checked"),
  };

  return (
    <Card title={t("New services from your sources")} sub={data?.checked_at ? t("Looked {time}", { time: when(data.checked_at, lang) }) : undefined}
      action={canAct && data?.enabled ? <button className="btn small" data-testid="look-for-services" disabled={data.looking} onClick={() => void look()}>{data.looking ? t("Looking…") : t("Look for new services")}</button> : undefined}>
      <p className="muted small">{t("Services that projects publish for OpsTend. Nothing is installed: an added service is a draft that runs in a sandbox until its checks pass and an administrator approves it.")}</p>
      {error && <p className="banner warn">{error}</p>}
      {data && !data.enabled && <Empty>{t("No source is switched on.")}</Empty>}
      {data?.enabled && !data.checked_at && !data.looking && <Empty>{t("Not looked yet.")}</Empty>}
      {data?.found.map((item) => (
        <div className="item stack" key={item.key} data-testid="found-service">
          <div className="row between">
            <b>{item.name} <span className="muted small">v{item.version}</span></b>
            <span className="small muted">{item.repository
              ? <a href={item.repository} target="_blank" rel="noreferrer">{item.repository.replace("https://github.com/", "")}</a>
              : item.source}{item.release ? ` · ${item.release}` : ""}</span>
          </div>
          {item.description && <span>{item.description}</span>}
          <div className="row wrap small">
            {item.builtin_version && (item.newer
              ? <span className="pill info">{t("Newer than the built-in version {version}", { version: item.builtin_version })}</span>
              : <span className="pill plain">{t("Built in as version {version}", { version: item.builtin_version })}</span>)}
            {item.provides.length > 0 && <span className="pill plain">{t("Says it is a system service: {slots}", { slots: item.provides.join(", ") })}</span>}
            {item.images.map((image) => (
              <span key={image.service} className={`pill ${SIGNATURE_PILL[image.signature]} plain`} title={image.detail}>{image.service}: {signatureText[image.signature]}</span>
            ))}
            <a href={item.file_url} target="_blank" rel="noreferrer">{t("Read the adapter")}</a>
          </div>
          {item.images.map((image) => image.pinned && <span key={image.service} className="small muted" style={{ overflowWrap: "anywhere" }}>{image.pinned}{image.signer ? ` · ${image.detail}` : ""}</span>)}
          {item.notes.map((note, i) => <span key={i} className="small muted">{note.text}</span>)}
          {item.problems.length > 0 && (
            <ul className="checklist">{item.problems.map((p, i) => <li key={i}><span className="attn">!</span><span>{p.text}</span></li>)}</ul>
          )}
          <div className="row">
            {item.in_catalog
              ? <a className="btn small" href={href(`/apps/install/${encodeURIComponent(item.in_catalog.id)}${item.in_catalog.pending ? "?pending=1" : ""}`)}>{t("In the catalog as a draft: try it in a sandbox")}</a>
              : canAct && item.problems.length === 0 && (
                <button className="btn small primary" disabled={busy === item.key} onClick={() => void take(item)}>{t("Add to the catalog as a draft")}</button>
              )}
          </div>
        </div>
      ))}
      {data && data.gaps.length > 0 && (
        <details className="small">
          <summary>{t("What could not be checked ({count})", { count: data.gaps.length })}</summary>
          <ul>{data.gaps.map((gap, i) => <li key={i}>{gap.source}{gap.subject ? ` · ${gap.subject}` : ""}: {gap.text}</li>)}</ul>
        </details>
      )}
      <SourceSettings />
    </Card>
  );
}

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
        <fieldset key={index} className="stack" disabled={!isAdmin}>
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
