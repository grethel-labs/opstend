import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Loading } from "../components/ui";
import { href, useCan, useData, useT, useTn } from "../lib";

export type EngineCard = {
  id: string; name: string; adapter: string; state: string; host: string | null; host_name: string | null;
  gpu: boolean; gpu_name: string; gpu_memory: { used_mb: number | null; total_mb: number } | null;
  memory_mb: number; model: string; model_name: string; context: number | null;
  checks: { ok: number; all: number }; speed: number | null; connected: boolean;
};
export type GatewayCard = {
  id: string; name: string; state: string; host: string | null; host_name: string | null;
  checks: { ok: number; all: number }; engines: string[];
};
export type EngineChoice = {
  adapter: string; model: string; name: string; purpose: string; gpu: boolean; size: number;
  context: number; need_mb: number; budget_mb: number; memory_mb: number; cpus: number;
  speed: number | null; tools: boolean; fits: boolean; reasons: string[]; notes: string[];
  wait: string; preselected: boolean;
};
type HostChoice = { id: string; name: string; address: string; gpu: "yes" | "unknown" | "no" };
type Choices = { host: string; names: string; engines: EngineChoice[]; gateway: GatewayCard | null };

const gb = (bytes: number) => (bytes / 1e9).toFixed(1);
const key = (c: EngineChoice) => `${c.adapter}/${c.model}`;

/** Each engine and the gateway, as they run now. */
export function InferenceCards({ engines, gateway }: { engines: EngineCard[]; gateway: GatewayCard | null }) {
  const t = useT();
  const tn = useTn();
  if (!engines.length && !gateway) return null;
  const checks = (c: { ok: number; all: number }) => (c.all ? t("Checks {ok}/{all}", { ok: c.ok, all: c.all }) : t("No checks"));
  return (
    <div className="stack" data-testid="inference-cards">
      {engines.map((e) => (
        <div key={e.id} className="slot" data-testid="engine-card">
          <div className="row between">
            <a className="chip role-system" href={href(`/apps/${e.id}`)}>{e.name}</a>
            <span className="small">{e.state === "running" ? t("Running") : e.state}</span>
          </div>
          <span><b>{e.model_name}</b>{e.context ? ` · ${tn("{tokens} token context", "{tokens} tokens context", e.context, { tokens: e.context.toLocaleString() })}` : ""}</span>
          <span className="small muted">
            {e.host_name ?? e.host} · {e.gpu ? (e.gpu_name || t("on the GPU")) : t("on the CPU")} · {t("reserves {memory} MB memory", { memory: e.memory_mb })}
            {e.gpu_memory && e.gpu_memory.used_mb != null && ` · ${t("GPU memory {used} of {total} MB in use", { used: e.gpu_memory.used_mb, total: e.gpu_memory.total_mb })}`}
          </span>
          <span className="small">
            {checks(e.checks)}
            {e.speed != null && ` · ${t("{speed} tokens/s in the last answer", { speed: e.speed })}`}
            {gateway && ` · ${e.connected ? t("connected to the gateway") : t("not connected to the gateway yet")}`}
          </span>
        </div>
      ))}
      {gateway && (
        <div className="slot" data-testid="gateway-card">
          <div className="row between">
            <a className="chip role-system" href={href(`/apps/${gateway.id}`)}>{gateway.name}</a>
            <span className="small">{gateway.state === "running" ? t("Running") : gateway.state}</span>
          </div>
          <span className="small muted">{gateway.host_name ?? gateway.host} · {checks(gateway.checks)}</span>
          <span className="small">
            {gateway.engines.length
              ? t("Connects: {engines}", { engines: gateway.engines.join(", ") })
              : t("No engine is connected: Zorec cannot use a local model through it yet.")}
          </span>
        </div>
      )}
    </div>
  );
}

/** One choice: an engine for the model, the gateway beside it, connected, and Zorec using it. */
export function SetupForm({ hosts, start }: { hosts: HostChoice[]; start: (create: () => Promise<Job>) => void }) {
  const t = useT();
  const tn = useTn();
  const [host, setHost] = useState(hosts[0]?.id ?? "");
  const { data } = useData<Choices>(host ? `/api/model-service/choices?host=${encodeURIComponent(host)}` : null, []);
  const [picked, setPicked] = useState("");
  const [names, setNames] = useState("");
  const [use, setUse] = useState(true);
  useEffect(() => {
    if (!data) return;
    const first = data.engines.find((c) => c.preselected) ?? data.engines.find((c) => c.fits);
    setPicked(first ? key(first) : "");
    setNames(data.names);
  }, [data]);
  if (!hosts.length) return <p className="small muted">{t("No Linux host with Podman yet.")}</p>;
  const usable = (data?.engines ?? []).filter((c) => c.fits);
  const other = (data?.engines ?? []).filter((c) => !c.fits);
  const chosen = usable.find((c) => key(c) === picked);
  const hostName = hosts.find((h) => h.id === host)?.name ?? host;
  const where = (c: EngineChoice) => (c.gpu ? t("on the GPU") : t("on the CPU"));
  return (
    <form className="stack" data-testid="inference-setup" onSubmit={(e) => {
      e.preventDefault();
      if (!chosen) return;
      start(() => api.post<Job>("/api/model-service/setup", { host, adapter: chosen.adapter, model: chosen.model, names, use }));
    }}>
      <label className="lbl">{t("Host")}
        <select className="field" name="inference-host" value={host} onChange={(e) => setHost(e.target.value)}>
          {hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select></label>
      {!data ? <Loading /> : (
        <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
          <legend className="lbl">{t("Model")}</legend>
          {usable.length === 0 && <p className="small muted">{t("No model fits on this host.")}</p>}
          {usable.map((c) => (
            <label key={key(c)} className="chk" style={{ alignItems: "flex-start" }}>
              <input type="radio" name="inference-model" value={key(c)} checked={picked === key(c)} onChange={() => setPicked(key(c))} />
              <span className="stack" style={{ gap: 2 }}>
                <span><b>{c.name}</b> · {where(c)}</span>
                <span className="small muted">
                  {c.speed != null ? t("about {speed} tokens/s", { speed: c.speed }) : t("speed not measured on this kind of machine")}
                  {" · "}{tn("{tokens} token context", "{tokens} tokens context", c.context, { tokens: c.context.toLocaleString() })}
                  {" · "}{tn("{size} GB download, reserves {memory} MB memory and {cpus} CPU", "{size} GB download, reserves {memory} MB memory and {cpus} CPUs", c.cpus, { size: gb(c.size), memory: c.memory_mb, cpus: c.cpus })}
                </span>
                {c.notes.map((n) => <span key={n} className="small">{n}</span>)}
              </span>
            </label>
          ))}
          {other.length > 0 && (
            <details className="small">
              <summary>{t("Not possible on this host: {count}", { count: other.length })}</summary>
              <ul>{other.map((c) => <li key={key(c)}>{c.name} · {where(c)}: {c.reasons.join("; ")}</li>)}</ul>
            </details>
          )}
          <label className="lbl">{t("Address or name clients use")}
            <input className="field mono" name="inference-names" value={names} onChange={(e) => setNames(e.target.value)} />
            <span className="help">{t("It goes into the service's own certificate. Several are separated by commas.")}</span></label>
          <label className="chk"><input type="checkbox" name="inference-use" checked={use} onChange={(e) => setUse(e.target.checked)} />{t("Zorec uses this model once it answers (AI is turned on; a model Zorec uses now stays as the fallback)")}</label>
          {chosen && (
            <p className="small" data-testid="inference-plan">
              {data.gateway
                ? t("One job: installs the engine for {model} on {host}, connects the AI gateway {gateway} to it and checks a real answer.", { model: chosen.name, host: hostName, gateway: data.gateway.name })
                : t("One job: installs the engine for {model} and the AI gateway on {host}, connects them and checks a real answer.", { model: chosen.name, host: hostName })}
              {" "}{t("The first start downloads {size} GB before the service answers. The job waits up to {wait} and shows how far the download is.", { size: gb(chosen.size), wait: chosen.wait })}
            </p>
          )}
        </fieldset>
      )}
      <div><button className="btn primary" disabled={!chosen}>{t("Prepare")}</button></div>
    </form>
  );
}

type TableModel = {
  id: string; name: string; repository: string; file: string; quantization: string | null; size: number;
  draft: boolean; origin: { kind: string; by?: string; at?: string } | null;
  profiles: Record<string, { context: number; draft: boolean }> | null;
};
type Scan = { state?: string; scanner?: string | null; rules_version?: string; reason?: string };
type Candidate = {
  repository: string; revision: string | null; publisher: string | null; license: string | null;
  checked_at: string | null; state: string; error: string | null; admission: string; admission_reason: string | null;
  artifacts: { file: string; size_bytes: number | null; sha256: string | null; pin_state: string; malware_scan: Scan }[];
};
type Verification = {
  state: "checking" | "done"; repository: string; revision: string; files: string[]; verified: boolean;
  error: string | null; artifacts: { sha256: string; state: string; reason: string | null; malware_scan: Scan }[];
};
type Discovery = { approved: string[]; scanner_ready: boolean; candidates: Candidate[]; verification: Verification | null };
type TableEngine = {
  id: string; name: string; active: { id: string; profile: string }; error?: string; discovery?: Discovery;
  options_changed?: boolean;
  models?: Record<string, { downloaded: boolean; download?: { bytes?: number; total?: number } | null }>;
};
type BatteryCheck = { name: string; ok: boolean; value: string; limit: string };
type ModelTableData = {
  models: TableModel[]; engines: TableEngine[];
  battery: { model: string; profile: string; ok: boolean; checks: BatteryCheck[] } | null;
};
type HubFile = {
  file: string; size: number; quantization: string; kind: string; draft?: string;
  profiles?: Record<string, { need_mb: number; budget_mb: number; fits: boolean }>;
};

/** The live model table: what engines can load, which runs, switching and replacing it. */
export function ModelTable({ start }: { start: (create: () => Promise<Job>) => void }) {
  const t = useT();
  const { data, reload } = useData<ModelTableData>("/api/model-table", ["job"]);
  const [adding, setAdding] = useState(false);
  // A verification has no job of its own: read again while an engine says it is checking.
  const checking = !!data?.engines.some((e) => e.discovery?.verification?.state === "checking");
  useEffect(() => {
    if (!checking) return;
    const timer = setInterval(reload, 4000);
    return () => clearInterval(timer);
  }, [checking, reload]);
  if (!data) return <Loading />;
  const engine = data.engines[0];
  const profileName = (p: string) => (p === "fast" ? t("fast (MTP, 262,144 tokens)") : p === "long" ? t("long (no MTP, up to the model's most)") : p);
  const replace = (to: string, profile: string) =>
    start(() => api.post<Job>("/api/model-service/replace", { to, profile, engine: engine?.id ?? "" }));
  return (
    <div className="stack" data-testid="model-table">
      <h3 className="lbl">{t("Models")}</h3>
      {data.engines.map((e) => (
        <p key={e.id} className="small">
          {e.error
            ? t("{engine} did not say which models it has: {reason}", { engine: e.name, reason: e.error })
            : t("{engine} runs {model} with the profile {profile}.", { engine: e.name, model: e.active.id || "–", profile: profileName(e.active.profile || "–") })}
        </p>
      ))}
      <div className="table-wrap" tabIndex={0}>
        <table>
          <thead><tr><th>{t("Model")}</th><th>{t("Size")}</th><th>{t("Origin")}</th><th>{t("On the engine")}</th><th /></tr></thead>
          <tbody>
            {data.models.map((m) => {
              const on = engine?.models?.[m.id];
              const active = engine?.active.id === m.id;
              const other = active && engine?.active.profile === "fast" ? "long" : "fast";
              return (
                <tr key={m.id} data-testid="model-row">
                  <td><b>{m.name}</b><br /><span className="small muted mono">{m.id}</span></td>
                  <td>{gb(m.size)} GB{m.quantization ? ` · ${m.quantization}` : ""}{m.draft ? ` · ${t("MTP head")}` : ""}</td>
                  <td className="small">{m.origin?.kind === "added" ? t("added by {who}", { who: m.origin.by || "–" }) : t("suggested by the release")}</td>
                  <td className="small">{active ? t("active") : on?.downloaded ? t("downloaded") : t("not downloaded")}</td>
                  <td>
                    {engine && !engine.error && active && engine.options_changed && (
                      <button className="btn" data-testid="apply-options" onClick={() => replace(m.id, engine.active.profile)}>{t("Apply the new options")}</button>
                    )}
                    {engine && !engine.error && (active
                      ? <button className="btn" onClick={() => replace(m.id, other)}>{t("Switch to {profile}", { profile: other })}</button>
                      : <button className="btn" onClick={() => replace(m.id, "fast")}>{t("Replace the model")}</button>)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="small muted">{t("Replacing downloads and checks the new model while the old one answers, then switches (the AI pauses for one to two minutes), runs the standard battery, and deletes the old model only if every check passed; otherwise the old model comes back.")}</p>
      {data.battery && (
        <details className="small" data-testid="model-battery">
          <summary>{data.battery.ok ? t("Last standard battery: {model} passed", { model: data.battery.model }) : t("Last standard battery: {model} failed", { model: data.battery.model })}</summary>
          <ul>{data.battery.checks.map((c) => <li key={c.name}>{c.ok ? "✓" : "✗"} {c.name}: {c.value}{c.limit ? ` (${c.limit})` : ""}</li>)}</ul>
        </details>
      )}
      {adding ? <AddModel start={start} engine={engine?.id ?? ""} models={data.models} /> : (
        <div><button className="btn" onClick={() => setAdding(true)}>{t("Add from Hugging Face")}</button></div>
      )}
      {data.engines.map((e) => e.discovery && (
        <Discovered key={e.id} engine={e} discovery={e.discovery} models={data.models} start={start} reload={reload} />
      ))}
    </div>
  );
}

/** The candidates one engine found in its approved repositories (docs/design-model-candidates.md).
 *  Names and licenses are the registry's words: shown, never acted on. */
function Discovered({ engine, discovery, models, start, reload }: {
  engine: TableEngine; discovery: Discovery; models: TableModel[];
  start: (create: () => Promise<Job>) => void; reload: () => void;
}) {
  const t = useT();
  const admin = useCan("admin");
  const [error, setError] = useState("");
  const ask = async (path: string, body: object) => {
    setError("");
    try {
      await api.post(path, body);
      reload();
    } catch (e) { setError(String((e as Error).message ?? e)); }
  };
  const refresh = async () => {
    await ask("/api/model-table/refresh", { engine: engine.id });
    setTimeout(reload, 5000); // the engine reads in the background
  };
  return (
    <section className="stack" data-testid="model-candidates">
      <h3 className="lbl">{t("Discovered models on {engine}", { engine: engine.name })}</h3>
      {discovery.approved.length === 0 ? (
        <p className="small muted">
          {t("No repository is approved: name some in the setting “Approved Hugging Face model repositories” of the engine.")}{" "}
          <a href={href(`/apps/${engine.id}`)}>{engine.name}</a>
        </p>
      ) : (
        <>
          {!discovery.scanner_ready && (
            <div className="banner warn small" role="note">
              {t("This engine has no scanner rules (YARA-X), so it cannot verify files. Adding a discovered model stays closed until it does. Adding from Hugging Face by hand works as before, without this scan.")}
            </div>
          )}
          {admin && <div><button className="btn" onClick={refresh}>{t("Read the repositories again")}</button></div>}
          {error && <div className="banner warn small" role="alert">{error}</div>}
          {discovery.candidates.map((c) => (
            <CandidateCard key={`${c.repository}@${c.revision}`} candidate={c} engine={engine.id} discovery={discovery}
              models={models} start={start} admit={(files) => ask("/api/model-table/admit", { engine: engine.id, repository: c.repository, revision: c.revision, files })} />
          ))}
        </>
      )}
    </section>
  );
}

function CandidateCard({ candidate: c, engine, discovery, models, start, admit }: {
  candidate: Candidate; engine: string; discovery: Discovery; models: TableModel[];
  start: (create: () => Promise<Job>) => void; admit: (files: string[]) => void;
}) {
  const t = useT();
  const tn = useTn();
  const admin = useCan("admin");
  const operator = useCan("operator");
  const [picked, setPicked] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);
  const v = discovery.verification;
  const mine = v && v.repository === c.repository && v.revision === c.revision ? v : null;
  const listing: Record<string, string> = {
    fresh: t("listing is current"), stale: t("listing is old: the last read failed"),
    unavailable: t("could not be read"), pending: t("not read yet"),
  };
  const admission: Record<string, string> = {
    pending: t("not verified"), checking: t("being verified"), verified: t("verified"), blocked: t("blocked"),
  };
  const nameOf = (sha: string) => c.artifacts.find((a) => a.sha256 === sha)?.file ?? sha.slice(0, 12);
  const bytes = c.artifacts.filter((a) => picked.includes(a.file)).reduce((sum, a) => sum + (a.size_bytes ?? 0), 0);
  return (
    <div className="slot stack" data-testid="model-candidate">
      <div className="row between">
        <b className="mono">{c.repository}</b>
        <span className="small">{admission[c.admission] ?? c.admission}</span>
      </div>
      <span className="small muted">
        {t("Commit {commit}, license {license}", { commit: c.revision?.slice(0, 12) || "–", license: c.license || "–" })}
        {" · "}{listing[c.state] ?? c.state}
        {c.checked_at && ` · ${t("last check {time}", { time: new Date(c.checked_at).toLocaleString() })}`}
      </span>
      {c.error && <span className="small">{c.error}</span>}
      {c.admission !== "pending" && c.admission_reason && <span className="small muted">{c.admission_reason}</span>}
      <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0, gap: 4 }}>
        <legend className="small">{t("Files")}</legend>
        {c.artifacts.map((a) => (
          <label key={a.file} className="chk" style={{ alignItems: "flex-start" }}>
            <input type="checkbox" checked={picked.includes(a.file)} disabled={!admin || a.pin_state !== "pinned"}
              onChange={(e) => setPicked(e.target.checked ? [...picked, a.file] : picked.filter((f) => f !== a.file))} />
            <span className="stack" style={{ gap: 2 }}>
              <span className="mono">{a.file}</span>
              <span className="small muted">
                {a.size_bytes != null ? `${gb(a.size_bytes)} GB` : "–"}
                {a.pin_state !== "pinned" && ` · ${t("the registry gives no size and SHA-256")}`}
                {` · ${t("ClamAV: {state}", { state: a.malware_scan.state ?? "–" })}`}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
      {mine && (
        <div className="small" data-testid="model-verification">
          <span>{mine.state === "checking" ? t("The engine is verifying these files in quarantine.") : mine.verified ? t("The engine verified these files.") : t("The verification did not pass.")}</span>
          {mine.error && <span> {mine.error}</span>}
          <ul>
            {mine.state === "checking"
              ? mine.files.map((f) => <li key={f} className="mono">{f}</li>)
              : mine.artifacts.map((a) => (
                <li key={a.sha256}>
                  <span className="mono">{nameOf(a.sha256)}</span>: {t("YARA-X: {state}", { state: a.malware_scan.state ?? a.state })}
                  {a.malware_scan.rules_version && `, ${t("rules {version}", { version: a.malware_scan.rules_version })}`}
                  {(a.reason ?? a.malware_scan.reason) && ` (${a.reason ?? a.malware_scan.reason})`}
                </li>
              ))}
          </ul>
        </div>
      )}
      {admin && (
        <div>
          <button className="btn" disabled={!discovery.scanner_ready || c.state !== "fresh" || v?.state === "checking" || picked.length < 1 || picked.length > 16}
            onClick={() => admit(picked)}>{t("Verify the files")}</button>
        </div>
      )}
      {picked.length > 0 && discovery.scanner_ready && (
        <span className="small muted">
          {tn("The engine downloads {count} file ({size} GB) into quarantine and keeps it; adding the model downloads it again.", "The engine downloads {count} files ({size} GB) into quarantine and keeps them; adding the model downloads them again.", picked.length, { count: picked.length, size: gb(bytes) })}
        </span>
      )}
      {mine?.state === "done" && mine.verified && operator && (adding
        ? <AddModel start={start} engine={engine} models={models} verified={{ repository: mine.repository, revision: mine.revision, files: mine.files }} />
        : <div><button className="btn primary" onClick={() => setAdding(true)}>{t("Add to the model table")}</button></div>)}
    </div>
  );
}

/** `verified`: a discovered candidate the engine verified; only those files are offered, and
 *  the server checks the verification again. */
function AddModel({ start, engine, models, verified }: {
  start: (create: () => Promise<Job>) => void; engine: string; models: TableModel[];
  verified?: { repository: string; revision: string; files: string[] };
}) {
  const t = useT();
  const [repository, setRepository] = useState(verified?.repository ?? "");
  const [like, setLike] = useState(models.find((m) => m.id === "qwen4-35b-a3b")?.id ?? "");
  const [found, setFound] = useState<{ revision: string; license: string; files: HubFile[] } | null>(null);
  const [file, setFile] = useState("");
  const [id, setId] = useState("");
  const [error, setError] = useState("");
  const look = async () => {
    setError(""); setFound(null);
    try {
      const q = new URLSearchParams({ repository, like, engine, revision: verified?.revision ?? "" });
      setFound(await api.get(`/api/model-table/inspect?${q}`));
    } catch (e) { setError(String((e as Error).message ?? e)); }
  };
  const offered = (name: string) => !verified || verified.files.includes(name);
  const chosen = found?.files.find((f) => f.file === file);
  // A draft head the engine did not verify is left out.
  const head = (f: HubFile) => (f.draft && offered(f.draft) ? f.draft : "");
  return (
    <form className="stack" data-testid="model-add" onSubmit={(e) => {
      e.preventDefault();
      if (!found || !chosen) return;
      start(() => api.post<Job>("/api/model-table", { repository, revision: found.revision, file, draft: head(chosen), like, id, engine, discovered: !!verified }));
    }}>
      <label className="lbl">{t("Hugging Face repository")}
        <input className="field mono" name="hub-repository" placeholder="owner/name" readOnly={!!verified} value={repository} onChange={(e) => setRepository(e.target.value)} /></label>
      <label className="lbl">{t("Same architecture as")}
        <select className="field" name="hub-like" value={like} onChange={(e) => setLike(e.target.value)}>
          <option value="">–</option>
          {models.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
        </select>
        <span className="help">{t("Its options, context and reviewed chat template are taken; the template in the file is never used.")}</span></label>
      <div><button type="button" className="btn" disabled={!repository} onClick={look}>{t("Look up")}</button></div>
      {error && <div className="banner warn small">{error}</div>}
      {found && (
        <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
          <legend className="small muted">{t("Commit {commit}, license {license}", { commit: found.revision.slice(0, 12), license: found.license || "–" })}</legend>
          {found.files.filter((f) => f.kind === "model" && offered(f.file)).map((f) => (
            <label key={f.file} className="chk" style={{ alignItems: "flex-start" }}>
              <input type="radio" name="hub-file" value={f.file} checked={file === f.file} onChange={() => setFile(f.file)} />
              <span className="stack" style={{ gap: 2 }}>
                <span className="mono">{f.file}</span>
                <span className="small muted">
                  {gb(f.size)} GB · {f.quantization || "–"}{head(f) ? ` · ${t("MTP head {file}", { file: head(f) })}` : ""}
                  {f.profiles && Object.entries(f.profiles).map(([name, p]) => ` · ${name}: ${p.fits ? t("fits ({need} MB)", { need: p.need_mb }) : t("does not fit ({need} of {budget} MB)", { need: p.need_mb, budget: p.budget_mb })}`).join("")}
                </span>
              </span>
            </label>
          ))}
          <label className="lbl">{t("Model id")}
            <input className="field mono" name="hub-id" placeholder="qwen4-35b-a3b-uncensored" value={id} onChange={(e) => setId(e.target.value)} /></label>
          <div><button className="btn primary" disabled={!chosen}>{t("Prepare")}</button></div>
        </fieldset>
      )}
    </form>
  );
}
