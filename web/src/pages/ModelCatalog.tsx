import { useEffect, useState } from "react";
import { api } from "../api";
import { Loading } from "../components/ui";
import { useData, useT } from "../lib";

type Scan = { state?: string; scanner?: string; scanner_version?: string; rules_version?: string; scanned_at?: string; covered_bytes?: number; findings?: string[]; reason?: string };
type Artifact = { file: string | null; size_bytes: number | null; sha256: string | null; pin_state: string | null; malware_scan: Scan | null };
type Check = { sha256: string | null; size_bytes: number | null; state: string | null; reason: string | null; malware_scan: Scan | null };
type Candidate = {
  engine: string; registry: string; repository: string; reference: string; revision: string | null; publisher: string | null;
  license: string | null; checked_at: string | null; state: string; error: string | null; requirements: Record<string, unknown>;
  admission: string; admission_reason: string | null; artifacts: Artifact[];
  verification: { state: string; files: string[]; verified: boolean; error: string | null; artifacts: Check[] } | null; may_install: boolean;
};
type EngineReport = { id: string; name: string; host_name: string; state: string; error: string | null; approved: string[]; candidates: Candidate[]; templates: string[] };
type Hosted = { provider: string; label: string; error: string | null; selection: { model: string; listed: boolean }; models: { id: string; class: string; backend: string | null; state: string; access: string; checked_at: string | null; selected: boolean }[] };
type Catalog = {
  checked_at: string; fallback: boolean; engines: EngineReport[]; hosted: Hosted[];
  shipped: { id: string; name: string; origin: string; license: string | null; size: number; gpu: boolean; context: number | null; release: string }[];
};

const gb = (bytes: number | null) => (bytes == null ? "?" : (bytes / 1e9).toFixed(2));

/** What can be run: shipped with this release, found in the registries the engines watch, and hosted. */
export function ModelCatalog() {
  const t = useT();
  const { data, error, reload } = useData<Catalog>("/api/model-service/catalog", ["job", "zorec.settings"]);
  const [note, setNote] = useState("");
  const checking = !!data?.engines.some((e) => e.candidates.some((c) => c.admission === "checking"));
  // The engine verifies in the background: look again while it does.
  useEffect(() => {
    if (!checking) return;
    const id = setInterval(reload, 5000);
    return () => clearInterval(id);
  }, [checking, reload]);
  if (error) return <p className="small muted">{error}</p>;
  if (!data) return <Loading />;
  const act = async (path: string, body: unknown) => {
    setNote("");
    try { await api.post(path, body); reload(); } catch (e) { setNote(String((e as Error).message)); }
  };
  const state = (c: Candidate) => ({
    pending: t("Not verified yet"), checking: t("Being verified"), verified: t("Verified, may be installed"), blocked: t("Blocked"),
  }[c.admission] ?? c.admission);
  const scanText = (s: Scan | null) => !s ? t("scan: not run") : s.state === "no_findings"
    ? t("No findings in this scan ({scanner} {rules}, {bytes} bytes covered)", { scanner: s.scanner ?? "", rules: s.rules_version ?? "", bytes: s.covered_bytes ?? 0 })
    : s.state === "findings" ? t("Findings: {names}", { names: (s.findings ?? []).join(", ") })
    : s.state === "incomplete_coverage" ? t("Incomplete coverage: the scanner does not cover the whole file")
    : s.state === "scanner_error" ? t("Scanner error: {reason}", { reason: s.reason ?? "" })
    : t("scan: {state}", { state: s.state ?? "" });
  return (
    <div className="stack" data-testid="model-catalog">
      <h3 className="lbl">{t("Model catalog")}</h3>
      {data.fallback && <div className="banner warn small">{t("A registry or engine does not answer. The models shipped with this release stay available.")}</div>}
      {note && <div className="banner warn small">{note}</div>}
      <details open>
        <summary>{t("Shipped with this release: {count}", { count: data.shipped.length })}</summary>
        <ul className="small">{data.shipped.map((m) => <li key={m.id}><b>{m.name}</b> · {gb(m.size)} GB · {m.origin} · {m.license ?? "?"}</li>)}</ul>
      </details>
      {data.engines.map((e) => (
        <div key={e.id} className="slot" data-testid="catalog-engine">
          <div className="row between">
            <b>{e.name} · {e.host_name}</b>
            <span className="small">{e.state === "ok" ? t("Registries read") : e.state === "stopped" ? t("Stopped") : t("Not reachable")}</span>
          </div>
          {e.error && <span className="small">{e.error}</span>}
          <span className="small muted">{e.approved.length ? t("Watched repositories: {names}", { names: e.approved.join(", ") }) : t("No repository is watched. Add one to the engine's setting \"Approved Hugging Face model repositories\".")}</span>
          {e.state === "ok" && e.approved.length > 0 && (
            <div><button className="btn small" onClick={async () => {
              setNote("");
              try {
                const r = await api.post<{ state: string }>("/api/model-service/catalog/refresh", { engine: e.id });
                setNote(r.state === "unsupported" ? t("This engine release cannot read its registries on request; it does so every 15 minutes.") : t("Reading the registries. Reload in a moment."));
              } catch (x) { setNote(String((x as Error).message)); }
            }}>{t("Refresh now")}</button></div>
          )}
          {e.candidates.map((c) => (
            <details key={`${c.repository}@${c.reference}`} className="small" data-testid="catalog-candidate">
              <summary><b>{c.repository}</b> · {c.state === "fresh" ? t("discovered") : c.state === "stale" ? t("stale: registry did not answer") : c.state === "pending" ? t("being read") : t("unavailable")} · {state(c)}</summary>
              <div className="stack">
                <span>{t("Origin: {registry}, publisher {publisher}, license {license}", { registry: c.registry, publisher: c.publisher ?? "?", license: c.license ?? "?" })}</span>
                <span className="mono">{c.revision ?? "–"}</span>
                <span>{t("Last checked: {when}", { when: c.checked_at ?? "–" })}{c.error ? ` · ${c.error}` : ""}</span>
                {c.requirements.architecture != null && <span>{t("Needs: runtime for {arch}", { arch: String(c.requirements.architecture) })}{c.requirements.context_tokens ? ` · ${String(c.requirements.context_tokens)} tokens` : ""}</span>}
                {c.admission_reason && <span className="muted">{c.admission_reason}</span>}
                <ul>
                  {c.artifacts.map((a) => (
                    <li key={a.file ?? ""}>
                      <label className="chk">
                        <input type="checkbox" name={`pick-${c.repository}-${a.file}`} disabled={a.pin_state !== "pinned"} data-file={a.file ?? ""} />
                        <span><span className="mono">{a.file}</span> · {gb(a.size_bytes)} GB · {a.pin_state === "pinned" ? t("size and SHA-256 pinned") : t("not pinned")} · {scanText(a.malware_scan)}</span>
                      </label>
                    </li>
                  ))}
                </ul>
                {c.verification && c.verification.artifacts.map((a) => (
                  <span key={a.sha256 ?? ""}>{t("Admission: {state}", { state: a.state ?? "" })} · {scanText(a.malware_scan)}{a.reason ? ` · ${a.reason}` : ""}</span>
                ))}
                {c.revision && (
                  <form className="row" onSubmit={(ev) => {
                    ev.preventDefault();
                    const form = new FormData(ev.currentTarget);
                    const root = ev.currentTarget.closest("details");
                    const files = Array.from(root?.querySelectorAll<HTMLInputElement>("input[type=checkbox]:checked") ?? []).map((i) => i.dataset.file ?? "");
                    const kind = (ev.nativeEvent as SubmitEvent).submitter?.getAttribute("name");
                    if (kind === "install") {
                      const [main, ...more] = files;
                      void act("/api/model-service/catalog/install", { engine: e.id, repository: c.repository, revision: c.revision, file: main, template: String(form.get("template")), artifacts: more.map((f) => ({ type: "shard", file: f })) });
                    } else void act("/api/model-service/catalog/admit", { engine: e.id, repository: c.repository, revision: c.revision, files });
                  }}>
                    <button className="btn small" name="admit" disabled={c.admission === "checking"}>{t("Verify selected files")}</button>
                    <select className="field" name="template" aria-label={t("Chat template")}>{e.templates.map((n) => <option key={n}>{n}</option>)}</select>
                    <button className="btn small primary" name="install" disabled={!c.may_install}>{t("Install")}</button>
                  </form>
                )}
              </div>
            </details>
          ))}
        </div>
      ))}
      {data.hosted.map((h) => (
        <div key={h.provider} className="slot" data-testid="catalog-hosted">
          <b>{h.label}</b>
          <span className="small muted">{t("These models run at the provider. They are not downloaded or scanned here; the gateway refreshes the list after sign-in and periodically.")}</span>
          {h.error && <span className="small">{h.error}</span>}
          {!h.selection.listed && h.selection.model && <span className="small">{t("{model} is no longer listed. It stays selected; choose another when you want to.", { model: h.selection.model })}</span>}
          <ul className="small">
            {h.models.map((m) => (
              <li key={m.id}><span className="mono">{m.id}</span> · {m.backend ?? m.class} · {m.state === "fresh" ? t("listed") : m.state === "stale" ? t("stale list") : m.state === "unavailable" ? t("unavailable") : t("not confirmed")} · {m.access === "account" ? t("confirmed for the account") : t("access unconfirmed")}{m.checked_at ? ` · ${m.checked_at}` : ""}</li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
