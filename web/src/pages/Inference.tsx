import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Loading } from "../components/Loading";
import { Button, Choice, Field, Link, List, Section, State, Switch, Table, type ActionResult, type Tone } from "../elements";
import { useCan, useData, useT, useTn } from "../lib";
import { Flow } from "../look/drawings";
import "./ai.css";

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

export type Start = (create: () => Promise<Job>) => Promise<ActionResult>;

const enc = encodeURIComponent;
const gb = (bytes: number) => (bytes / 1e9).toFixed(1);
const key = (c: EngineChoice) => `${c.adapter}/${c.model}`;

/** Each engine and the gateway, as they run now. */
export function InferenceCards({ engines, gateway }: { engines: EngineCard[]; gateway: GatewayCard | null }) {
  const t = useT();
  const tn = useTn();
  if (!engines.length && !gateway) return null;
  const checks = (c: { ok: number; all: number }) => (c.all ? t("Checks {ok}/{all}", { ok: c.ok, all: c.all }) : t("No checks"));
  const cards: ({ id: string; name: string; engine: EngineCard } | { id: string; name: string; gateway: GatewayCard })[] = [
    ...engines.map((e) => ({ id: e.id, name: e.name, engine: e })),
    ...(gateway ? [{ id: gateway.id, name: gateway.name, gateway }] : []),
  ];
  const head = (c: { id: string; name: string; state: string }) => (
    <div className="row between">
      <Link id={`models/running/${enc(c.id)}/open`} name={c.name} to={`/apps/${c.id}`} />
      <State tone={c.state === "running" ? "ok" : "plain"}>{c.state === "running" ? t("Running") : c.state}</State>
    </div>
  );
  return (
    <div data-testid="inference-cards">
      <List id="models/running" name={t("Running")} items={cards} idOf={(c) => enc(c.id)} nameOf={(c) => c.name}>
        {(card) => {
          if ("gateway" in card) {
            const g = card.gateway;
            return (
              <div className="stack ai-card" data-testid="gateway-card">
                {head(g)}
                <span className="small muted">{g.host_name ?? g.host} · {checks(g.checks)}</span>
                <span className="small">
                  {g.engines.length
                    ? t("Connects: {engines}", { engines: g.engines.join(", ") })
                    : t("No engine is connected: Zorec cannot use a local model through it yet.")}
                </span>
              </div>
            );
          }
          const e = card.engine;
          return (
            <div className="stack ai-card" data-testid="engine-card">
              {head(e)}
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
          );
        }}
      </List>
    </div>
  );
}

/** One choice: an engine for the model, the gateway beside it, connected, and Zorec using it. */
export function SetupForm({ hosts, start }: { hosts: HostChoice[]; start: Start }) {
  const t = useT();
  const tn = useTn();
  const [host, setHost] = useState(hosts[0]?.id ?? "");
  const { data } = useData<Choices>(host ? `/api/model-service/choices?host=${enc(host)}` : null, []);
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
  const prepare = async (): Promise<ActionResult> => {
    if (!chosen) return { ok: false, reason: t("Choose a model") };
    return start(() => api.post<Job>("/api/model-service/setup", { host, adapter: chosen.adapter, model: chosen.model, names, use }));
  };
  return (
    <form className="stack" data-testid="inference-setup" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
      <Choice id="models/setup/host" name={t("Host")} field="inference-host" value={host} onChange={setHost} options={hosts.map((h) => ({ value: h.id, name: h.name }))} />
      {!data ? <Loading /> : (
        <>
          {usable.length === 0 && <p className="small muted">{t("No model fits on this host.")}</p>}
          {usable.length > 0 && (
            <Choice id="models/setup/model" name={t("Model")} look="list" field="inference-model" value={picked} onChange={setPicked}
              options={usable.map((c) => ({
                value: key(c), name: `${c.name} · ${where(c)}`,
                help: (
                  <span className="ai-help">
                    <span>
                      {c.speed != null ? t("about {speed} tokens/s", { speed: c.speed }) : t("speed not measured on this kind of machine")}
                      {" · "}{tn("{tokens} token context", "{tokens} tokens context", c.context, { tokens: c.context.toLocaleString() })}
                      {" · "}{tn("{size} GB download, reserves {memory} MB memory and {cpus} CPU", "{size} GB download, reserves {memory} MB memory and {cpus} CPUs", c.cpus, { size: gb(c.size), memory: c.memory_mb, cpus: c.cpus })}
                    </span>
                    {c.notes.map((n) => <span key={n}>{n}</span>)}
                  </span>
                ),
              }))} />
          )}
          {other.length > 0 && (
            <details className="small ai-more">
              <summary>{t("Not possible on this host: {count}", { count: other.length })}</summary>
              <ul>{other.map((c) => <li key={key(c)}>{c.name} · {where(c)}: {c.reasons.join("; ")}</li>)}</ul>
            </details>
          )}
          <Field id="models/setup/names" name={t("Address or name clients use")} field="inference-names" mono value={names} onChange={setNames}
            help={t("It goes into the service's own certificate. Several are separated by commas.")} />
          <Switch id="models/setup/use" name={t("Zorec uses this model once it answers (AI is turned on; a model Zorec uses now stays as the fallback)")} field="inference-use" on={use} onChange={setUse} />
          {chosen && (
            <p className="small" data-testid="inference-plan">
              {data.gateway
                ? t("One job: installs the engine for {model} on {host}, connects the AI gateway {gateway} to it and checks a real answer.", { model: chosen.name, host: hostName, gateway: data.gateway.name })
                : t("One job: installs the engine for {model} and the AI gateway on {host}, connects them and checks a real answer.", { model: chosen.name, host: hostName })}
              {" "}{t("The first start downloads {size} GB before the service answers. The job waits up to {wait} and shows how far the download is.", { size: gb(chosen.size), wait: chosen.wait })}
            </p>
          )}
        </>
      )}
      <div><Button id="models/setup/prepare" name={t("Prepare")} look="primary" effect="change" submit call="POST /api/model-service/setup"
        disabled={!chosen && t("Choose a model")} onPress={prepare} /></div>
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
export function ModelTable({ start }: { start: Start }) {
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
  const act = (m: TableModel) => {
    const active = engine?.active.id === m.id;
    const other = active && engine?.active.profile === "fast" ? "long" : "fast";
    const base = `models/table/${enc(m.id)}`;
    if (!engine || engine.error) return null;
    return (
      <div className="row">
        {active && engine.options_changed && (
          <Button id={`${base}/apply`} name={t("Apply the new options")} data-testid="apply-options" effect="change" call="POST /api/model-service/replace"
            onPress={() => replace(m.id, engine.active.profile)} />
        )}
        {active
          ? <Button id={`${base}/switch`} name={t("Switch to {profile}", { profile: other })} effect="change" call="POST /api/model-service/replace" onPress={() => replace(m.id, other)} />
          : <Button id={`${base}/replace`} name={t("Replace the model")} effect="change" call="POST /api/model-service/replace" onPress={() => replace(m.id, "fast")} />}
      </div>
    );
  };
  return (
    <>
      <Section id="models/table" name={t("Models")} data-testid="model-table">
        {data.engines.map((e) => (
          <p key={e.id} className="small">
            {e.error
              ? t("{engine} did not say which models it has: {reason}", { engine: e.name, reason: e.error })
              : t("{engine} runs {model} with the profile {profile}.", { engine: e.name, model: e.active.id || "–", profile: profileName(e.active.profile || "–") })}
          </p>
        ))}
        <Table id="models/table/list" name={t("Models")} items={data.models} idOf={(m) => enc(m.id)} nameOf={(m) => m.name} columns={[
          { key: "model", name: t("Model"), cell: (m) => <div data-testid="model-row"><b>{m.name}</b><br /><span className="small muted mono">{m.id}</span></div> },
          { key: "size", name: t("Size"), cell: (m) => <>{gb(m.size)} GB{m.quantization ? ` · ${m.quantization}` : ""}{m.draft ? ` · ${t("MTP head")}` : ""}</> },
          { key: "origin", name: t("Origin"), cell: (m) => <span className="small">{m.origin?.kind === "added" ? t("added by {who}", { who: m.origin.by || "–" }) : t("suggested by the release")}</span> },
          { key: "engine", name: t("On the engine"), cell: (m) => <span className="small">{engine?.active.id === m.id ? t("active") : engine?.models?.[m.id]?.downloaded ? t("downloaded") : t("not downloaded")}</span> },
          { key: "do", name: t("Actions"), cell: act },
        ]} />
        <SwapWay />
        {data.battery && (
          <details className="small ai-more" data-testid="model-battery">
            <summary>{data.battery.ok ? t("Last standard battery: {model} passed", { model: data.battery.model }) : t("Last standard battery: {model} failed", { model: data.battery.model })}</summary>
            <ul>{data.battery.checks.map((c) => <li key={c.name}>{c.ok ? "✓" : "✗"} {c.name}: {c.value}{c.limit ? ` (${c.limit})` : ""}</li>)}</ul>
          </details>
        )}
        {adding ? <AddModel base="models/table/add" start={start} engine={engine?.id ?? ""} models={data.models} /> : (
          <div><Button id="models/table/add-open" name={t("Add from Hugging Face")} effect="look" onPress={() => setAdding(true)} /></div>
        )}
      </Section>
      {data.engines.map((e) => e.discovery && (
        <Discovered key={e.id} engine={e} discovery={e.discovery} models={data.models} start={start} reload={reload} />
      ))}
    </>
  );
}

/** What replacing a model does, in order. */
function SwapWay() {
  const t = useT();
  const stages = [
    { key: "check", name: t("Download and check"), note: t("the old model keeps answering") },
    { key: "switch", name: t("Switch the model"), note: t("the AI pauses for one to two minutes") },
    { key: "battery", name: t("Standard battery") },
    { key: "delete", name: t("Delete the old model"), note: t("only if every check passed; otherwise the old model comes back") },
  ];
  return <Flow label={t("Replacing downloads and checks the new model while the old one answers, then switches (the AI pauses for one to two minutes), runs the standard battery, and deletes the old model only if every check passed; otherwise the old model comes back.")}
    stages={stages.map((stage) => ({ things: [stage] }))} />;
}

/** The candidates one engine found in its approved repositories (docs/design-model-candidates.md).
 *  Names and licenses are the registry's words: shown, never acted on. */
function Discovered({ engine, discovery, models, start, reload }: {
  engine: TableEngine; discovery: Discovery; models: TableModel[];
  start: Start; reload: () => void;
}) {
  const t = useT();
  const admin = useCan("admin");
  const [error, setError] = useState("");
  const base = `models/discovered/${enc(engine.id)}`;
  const answer = async (sent: Promise<unknown>): Promise<ActionResult> => {
    setError("");
    try {
      await sent;
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message ?? e);
      setError(reason);
      return { ok: false, reason };
    }
  };
  const refresh = async () => {
    const done = await answer(api.post("/api/model-table/refresh", { engine: engine.id }));
    setTimeout(reload, 5000); // the engine reads in the background
    return done;
  };
  return (
    <Section id={base} name={t("Discovered models on {engine}", { engine: engine.name })} data-testid="model-candidates">
      {discovery.approved.length === 0 ? (
        <p className="small muted">
          {t("No repository is approved: name some in the setting “Approved Hugging Face model repositories” of the engine.")}{" "}
          <Link id={`${base}/engine`} name={engine.name} to={`/apps/${engine.id}`} />
        </p>
      ) : (
        <>
          {!discovery.scanner_ready && (
            <div className="banner warn small" role="note">
              {t("This engine has no scanner rules (YARA-X), so it cannot verify files. Adding a discovered model stays closed until it does. Adding from Hugging Face by hand works as before, without this scan.")}
            </div>
          )}
          {admin && <div><Button id={`${base}/refresh`} name={t("Read the repositories again")} effect="change" call="POST /api/model-table/refresh" asks={t("OpsTend asks the model repositories of {engine} what is new.", { engine: engine.name })} onPress={refresh} /></div>}
          {error && <div className="banner warn small" role="alert">{error}</div>}
          <List id={`${base}/candidates`} name={t("Discovered models on {engine}", { engine: engine.name })} items={discovery.candidates}
            idOf={(c) => enc(`${c.repository}@${c.revision}`)} nameOf={(c) => c.repository}>
            {(c) => (
              <CandidateCard candidate={c} base={`${base}/candidates/${enc(`${c.repository}@${c.revision}`)}`} engine={engine.id} discovery={discovery}
                models={models} start={start} admit={(files) => answer(api.post("/api/model-table/admit", { engine: engine.id, repository: c.repository, revision: c.revision, files }))} />
            )}
          </List>
        </>
      )}
    </Section>
  );
}

const ADMISSION_TONE: Record<string, Tone> = { verified: "ok", blocked: "bad", checking: "info" };

function CandidateCard({ candidate: c, base, engine, discovery, models, start, admit }: {
  candidate: Candidate; base: string; engine: string; discovery: Discovery; models: TableModel[];
  start: Start; admit: (files: string[]) => Promise<ActionResult>;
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
  const why = !discovery.scanner_ready ? t("This engine has no scanner rules (YARA-X), so it cannot verify files. Adding a discovered model stays closed until it does. Adding from Hugging Face by hand works as before, without this scan.")
    : c.state !== "fresh" ? (listing[c.state] ?? c.state)
    : v?.state === "checking" ? (admission.checking)
    : picked.length < 1 ? t("Choose at least one file.")
    : picked.length > 16 ? t("Choose at most 16 files.")
    : false;
  return (
    <div className="stack ai-card" data-testid="model-candidate">
      <div className="row between">
        <b className="mono ai-long">{c.repository}</b>
        <State tone={ADMISSION_TONE[c.admission] ?? "plain"}>{admission[c.admission] ?? c.admission}</State>
      </div>
      <span className="small muted">
        {t("Commit {commit}, license {license}", { commit: c.revision?.slice(0, 12) || "–", license: c.license || "–" })}
        {" · "}{listing[c.state] ?? c.state}
        {c.checked_at && ` · ${t("last check {time}", { time: new Date(c.checked_at).toLocaleString() })}`}
      </span>
      {c.error && <span className="small">{c.error}</span>}
      {c.admission !== "pending" && c.admission_reason && <span className="small muted">{c.admission_reason}</span>}
      <span className="small">{t("Files")}</span>
      {c.artifacts.map((a) => (
        <div key={a.file} className="ai-file">
          <Switch id={`${base}/file/${enc(a.file)}`} name={a.file} on={picked.includes(a.file)}
            disabled={!admin ? t("Only an administrator can change this.") : a.pin_state !== "pinned" && t("the registry gives no size and SHA-256")}
            onChange={(on) => setPicked((now) => (on ? [...now.filter((f) => f !== a.file), a.file] : now.filter((f) => f !== a.file)))} />
          <span className="small muted">
            {a.size_bytes != null ? `${gb(a.size_bytes)} GB` : "–"}
            {a.pin_state !== "pinned" && ` · ${t("the registry gives no size and SHA-256")}`}
            {` · ${t("ClamAV: {state}", { state: a.malware_scan.state ?? "–" })}`}
          </span>
        </div>
      ))}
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
          <Button id={`${base}/verify`} name={t("Verify the files")} effect="change" by="person" call="POST /api/model-table/admit" disabled={why} onPress={() => admit(picked)} />
        </div>
      )}
      {picked.length > 0 && discovery.scanner_ready && (
        <span className="small muted">
          {tn("The engine downloads {count} file ({size} GB) into quarantine and keeps it; adding the model downloads it again.", "The engine downloads {count} files ({size} GB) into quarantine and keeps them; adding the model downloads them again.", picked.length, { count: picked.length, size: gb(bytes) })}
        </span>
      )}
      {mine?.state === "done" && mine.verified && operator && (adding
        ? <AddModel base={`${base}/add`} start={start} engine={engine} models={models} verified={{ repository: mine.repository, revision: mine.revision, files: mine.files }} />
        : <div><Button id={`${base}/add-open`} name={t("Add to the model table")} look="primary" effect="look" onPress={() => setAdding(true)} /></div>)}
    </div>
  );
}

/** `verified`: a discovered candidate the engine verified; only those files are offered, and
 *  the server checks the verification again. */
function AddModel({ base, start, engine, models, verified }: {
  base: string; start: Start; engine: string; models: TableModel[];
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
  const prepare = async (): Promise<ActionResult> => {
    if (!found || !chosen) return { ok: false, reason: t("Choose a model") };
    return start(() => api.post<Job>("/api/model-table", { repository, revision: found.revision, file, draft: head(chosen), like, id, engine, discovered: !!verified }));
  };
  return (
    <form className="stack" data-testid="model-add" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
      <Field id={`${base}/repository`} name={t("Hugging Face repository")} field="hub-repository" mono placeholder="owner/name" readOnly={!!verified} value={repository} onChange={setRepository} />
      <Choice id={`${base}/like`} name={t("Same architecture as")} field="hub-like" value={like} onChange={setLike}
        options={[{ value: "", name: "–" }, ...models.map((m) => ({ value: m.id, name: m.id }))]}
        help={t("Its options, context and reviewed chat template are taken; the template in the file is never used.")} />
      <div><Button id={`${base}/look`} name={t("Look up")} effect="look" disabled={!repository && t("Give a repository.")} onPress={look} /></div>
      {error && <div className="banner warn small" role="alert">{error}</div>}
      {found && (
        <>
          <span className="small muted">{t("Commit {commit}, license {license}", { commit: found.revision.slice(0, 12), license: found.license || "–" })}</span>
          <Choice id={`${base}/file`} name={t("Files")} look="list" field="hub-file" value={file} onChange={setFile}
            options={found.files.filter((f) => f.kind === "model" && offered(f.file)).map((f) => ({
              value: f.file, name: f.file,
              help: <span className="ai-help"><span>
                {gb(f.size)} GB · {f.quantization || "–"}{head(f) ? ` · ${t("MTP head {file}", { file: head(f) })}` : ""}
                {f.profiles && Object.entries(f.profiles).map(([name, p]) => ` · ${name}: ${p.fits ? t("fits ({need} MB)", { need: p.need_mb }) : t("does not fit ({need} of {budget} MB)", { need: p.need_mb, budget: p.budget_mb })}`).join("")}
              </span></span>,
            }))} />
          <Field id={`${base}/model-id`} name={t("Model id")} field="hub-id" mono placeholder="qwen4-35b-a3b-uncensored" value={id} onChange={setId} />
          <div><Button id={`${base}/prepare`} name={t("Prepare")} look="primary" effect="change" submit call="POST /api/model-table"
            disabled={!chosen && t("Choose a model")} onPress={prepare} /></div>
        </>
      )}
    </form>
  );
}
