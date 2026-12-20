import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Card, Loading, useJobFlow } from "../components/ui";
import { href, useData, useT, useTn } from "../lib";
import { InferenceCards, ModelTable, SetupForm, type EngineCard, type GatewayCard } from "./Inference";

type HostChoice = { id: string; name: string; address: string; gpu: "yes" | "unknown" | "no" };
type State = {
  application: { id: string; name: string; adapter: string; state: string; model: string | null; host: string | null; host_name: string | null } | null;
  managed: { workload: string; provider: string; model: string; address: string } | null;
  connected: boolean;
  active: boolean;
  enabled: boolean;
  starting: { text: string; progress: number | null } | null;
  not_installable: string;
  hosts: HostChoice[];
  release: string;
  engines: EngineCard[];
  gateway: GatewayCard | null;
};
type Choice = {
  adapter: string; model: string; name: string; purpose: string; gpu: boolean; size: number;
  needs_memory_mb: number; memory_mb: number; cpus: number; free_memory_mb: number;
  context: number | null; tools: boolean; fits: boolean; reasons: string[]; notes: string[];
  wait: string; preselected: boolean;
};
type Source = {
  id: string; name: string; version: string; status: string; image: string | null; gpu: boolean;
  ok: boolean; missing: string[]; model: "table" | "select" | "text" | "none"; model_default: string;
  names: boolean; context: boolean; connection: boolean; url: string; port: number; preselected: boolean;
};
type Choices = { host: string; gpu: HostChoice["gpu"]; names: string; adapters: Source[]; choices: Choice[] };

const key = (c: Choice) => `${c.adapter}/${c.model}`;
const gb = (bytes: number) => (bytes / 1e9).toFixed(1);

/** The model service OpsTend runs for Zorec: set up in one job, and back in one job. */
export function ModelService({ guided = false }: { guided?: boolean }) {
  const t = useT();
  const { data, error } = useData<State>("/api/model-service", ["job", "zorec.settings"]);
  const flow = useJobFlow();
  if (error) return <div className="banner warn">{error}</div>;
  if (!data) return <Loading />;
  const app = data.application;
  if (guided) return (
    <Card title="Inference" sub={t("Choose a model that fits a host: OpsTend installs an engine for it and the AI gateway, connects them and lets Zorec use it, in one job.")}>
      <div className="stack" data-testid="model-service">
        <InferenceCards engines={data.engines ?? []} gateway={data.gateway ?? null} />
        {(data.engines?.length ?? 0) > 0 && <ModelTable start={flow.start} />}
        {app && <Status data={data} start={flow.start} />}
        {data.not_installable ? <div className="banner warn small">{data.not_installable}</div> : (
          <>
            <h3 className="lbl">{data.engines?.length || app ? t("Add a model") : t("Choose a model")}</h3>
            <SetupForm hosts={data.hosts} start={flow.start} />
            {!app && (
              <details className="small">
                <summary>{t("Other ways: the AI gateway alone, or engine and gateway in one application")}</summary>
                <RunForm hosts={data.hosts} start={flow.start} guided engines={data.engines ?? []} />
              </details>
            )}
          </>
        )}
      </div>
      {flow.dialog}
    </Card>
  );
  return (
    <Card title={t("Model service run by OpsTend")} sub={t("OpsTend runs the service on your host. A gateway can also connect to providers you configure.")}>
      <div className="stack" data-testid="model-service">
        {app ? (
          <>
            <div className="row between">
              <a className="chip role-system" href={href(`/apps/${app.id}`)}>{app.name}{app.host_name ? ` · ${app.host_name}` : ""}</a>
              {app.model && <span className="mono small">{app.model}</span>}
            </div>
            {data.starting && (
              <div className="stack" data-testid="model-service-starting">
                <span className="small">{data.starting.text}</span>
                {data.starting.progress != null && <div className="meter" role="progressbar" aria-label={t("Download of the model")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(data.starting.progress)}><span style={{ width: `${data.starting.progress}%` }} /></div>}
                <span className="small muted">{t("Until the service answers, Zorec stays as it is.")}</span>
              </div>
            )}
            {!data.starting && (
              <p className="small">
                {data.active
                  ? (data.enabled ? t("Zorec uses this model.") : t("Zorec would use this model; AI is off."))
                  : data.connected ? t("It is one of Zorec's model sources; Zorec uses another one now.")
                  : app.state === "running" ? t("Installed; Zorec does not use it.")
                  : t("Installed; it does not run yet.")}
              </p>
            )}
            <div className="row">
              {!data.connected && app.state === "running" && (
                <button className="btn primary" onClick={() => flow.start(() => api.post<Job>("/api/model-service/connect", {}))}>{t("Connect to Zorec")}</button>
              )}
              <button className="btn" onClick={() => flow.start(() => api.del<Job>("/api/model-service"))}>{t("Stop running the model service")}</button>
            </div>
          </>
        ) : data.not_installable ? (
          <div className="banner warn small">{data.not_installable}</div>
        ) : (
          <RunForm hosts={data.hosts} start={flow.start} guided={false} engines={data.engines ?? []} />
        )}
      </div>
      {flow.dialog}
    </Card>
  );
}

/** The model service Zorec uses now: whether it answers, and the way back. */
function Status({ data, start }: { data: State; start: (create: () => Promise<Job>) => void }) {
  const t = useT();
  const app = data.application;
  if (!app) return null;
  return (
    <>
      {data.starting && (
        <div className="stack" data-testid="model-service-starting">
          <span className="small">{data.starting.text}</span>
          {data.starting.progress != null && <div className="meter" role="progressbar" aria-label={t("Download of the model")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(data.starting.progress)}><span style={{ width: `${data.starting.progress}%` }} /></div>}
          <span className="small muted">{t("Until the service answers, Zorec stays as it is.")}</span>
        </div>
      )}
      {!data.starting && (
        <p className="small">
          {data.active
            ? (data.enabled ? t("Zorec uses this model.") : t("Zorec would use this model; AI is off."))
            : data.connected ? t("It is one of Zorec's model sources; Zorec uses another one now.")
            : app.state === "running" ? t("Installed; Zorec does not use it.")
            : t("Installed; it does not run yet.")}
          {data.managed?.model && <span className="mono small"> {data.managed.model}</span>}
        </p>
      )}
      <div className="row">
        {!data.connected && app.state === "running" && (
          <button className="btn primary" onClick={() => start(() => api.post<Job>("/api/model-service/connect", {}))}>{t("Connect to Zorec")}</button>
        )}
        <button className="btn" onClick={() => start(() => api.del<Job>("/api/model-service"))}>{t("Stop running the model service")}</button>
      </div>
    </>
  );
}

function RunForm({ hosts, start, guided, engines }: { hosts: HostChoice[]; start: (create: () => Promise<Job>) => void; guided: boolean; engines: EngineCard[] }) {
  const t = useT();
  const tn = useTn();
  const [host, setHost] = useState(hosts[0]?.id ?? "");
  const { data } = useData<Choices>(host ? `/api/model-service/choices?host=${encodeURIComponent(host)}` : null, []);
  const [source, setSource] = useState("");
  const [picked, setPicked] = useState("");
  const [modelText, setModelText] = useState("");
  const [names, setNames] = useState("");
  const [url, setUrl] = useState("");
  const [context, setContext] = useState("");
  const [use, setUse] = useState(true);

  const pick = (all: Choices, id: string) => {
    const found = all.adapters.find((a) => a.id === id);
    const mine = all.choices.filter((c) => c.adapter === id);
    setSource(id);
    setPicked(key(mine.find((c) => c.preselected) ?? mine.find((c) => c.fits && c.purpose !== "test") ?? { adapter: "", model: "" } as Choice));
    setModelText(found?.model_default ?? "");
    setUrl(found?.url ?? "");
  };

  useEffect(() => {
    if (!data) return;
    const localGateway = ["inference-gateway-vulkan", "inference-gateway"]
      .map((id) => data.adapters.find((a) => a.id === id && a.ok && data.choices.some((c) => c.adapter === id && c.fits && c.purpose !== "test")))
      .find(Boolean);
    const recommendation = guided
      ? localGateway ?? data.adapters.find((a) => a.id === "inference-gateway-remote" && a.ok)
      : data.adapters.find((a) => a.preselected) ?? data.adapters.find((a) => a.ok);
    pick(data, recommendation?.id ?? "");
    setNames(data.names);
  }, [data, guided]);

  if (!hosts.length) return <p className="small muted">{t("No Linux host with Podman yet.")}</p>;
  const adapters = data?.adapters ?? [];
  const locations: Record<string, string> = {
    "inference-gateway": t("Models on this host · CPU"),
    "inference-gateway-vulkan": t("Models on this host · GPU"),
    "inference-gateway-remote": t("Another host or an external provider"),
  };
  const usableSources = adapters.filter((a) => a.ok && (!guided || a.id in locations));
  const refused = adapters.filter((a) => !a.ok);
  const chosenSource = adapters.find((a) => a.id === source && a.ok);
  const choices = (data?.choices ?? []).filter((c) => c.adapter === source);
  const listed = chosenSource?.model === "table" || chosenSource?.model === "select";
  const usable = choices.filter((c) => c.fits);
  const other = choices.filter((c) => !c.fits);
  const chosen = listed ? choices.find((c) => key(c) === picked && c.fits) : choices.find((c) => c.fits);
  const where = (c: Choice) => (c.gpu ? t("on the GPU") : t("on the CPU"));
  const room = (c: Choice) => c.size
    ? tn("{size} GB download, reserves {memory} MB memory and {cpus} CPU", "{size} GB download, reserves {memory} MB memory and {cpus} CPUs", c.cpus, { size: gb(c.size), memory: c.memory_mb, cpus: c.cpus })
    : tn("Reserves {memory} MB memory and {cpus} CPU", "Reserves {memory} MB memory and {cpus} CPUs", c.cpus, { memory: c.memory_mb, cpus: c.cpus });

  return (
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      if (!chosen || !chosenSource) return;
      start(() => api.post<Job>("/api/model-service", {
        host, adapter: chosenSource.id, model: listed ? chosen.model : (chosenSource.model === "text" ? modelText : ""),
        names: chosenSource.names ? names : "", context: chosenSource.context && context ? Number(context) : null,
        url: chosenSource.connection ? "" : url, use,
      }));
    }}>
      <label className="lbl">{t("Host")}
        <select className="field" name="model-service-host" value={host} onChange={(e) => setHost(e.target.value)}>
          {hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select></label>
      {!data ? <Loading /> : (
        <>
          {guided ? <fieldset className="stack">
            <legend>{t("Where will the models run?")}</legend>
            {usableSources.map((a) => (
              <label className="row" key={a.id}>
                <input type="radio" name="inference-location" checked={source === a.id} onChange={() => pick(data, a.id)} />
                {locations[a.id]}
              </label>
            ))}
            <p className="small muted">{t("You can add external providers in the gateway after installation.")}</p>
          </fieldset> : <label className="lbl">{t("Service")}
            <select className="field" name="model-service-adapter" value={source} onChange={(e) => pick(data, e.target.value)}>
              {usableSources.map((a) => <option key={a.id} value={a.id}>{a.name} {a.version}{a.gpu ? ` · ${t("on the GPU")}` : ""}</option>)}
            </select>
            <span className="help">{t("The model service of grethel-labs is the default; an adapter of your own that provides an AI model and meets OpsTend's contract can be chosen too.")}</span></label>}
          {refused.length > 0 && (
            <details className="small">
              <summary>{t("Cannot run as Zorec's model: {count}", { count: refused.length })}</summary>
              <ul>{refused.map((a) => <li key={a.id}><b>{a.name}</b>: {a.missing.join(" ")}</li>)}</ul>
            </details>
          )}
          {chosenSource && (
            <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
              <legend className="lbl">{t("Model")}</legend>
              {usable.length === 0 && <p className="small muted">{t("No model of the service fits on this host.")}</p>}
              {listed ? usable.map((c) => (
                <label key={key(c)} className="chk" style={{ alignItems: "flex-start" }}>
                  <input type="radio" name="model-service-model" value={key(c)} checked={picked === key(c)} onChange={() => setPicked(key(c))} />
                  <span className="stack" style={{ gap: 2 }}>
                    <span><b>{c.name}</b> · {where(c)}</span>
                    <span className="small muted">{room(c)}</span>
                    {c.notes.map((n) => <span key={n} className="small">{n}</span>)}
                  </span>
                </label>
              )) : (
                <>
                  {chosenSource.model === "text" && (
                    <input className="field mono" name="model-service-model-text" aria-label={t("Model")} value={modelText} onChange={(e) => setModelText(e.target.value)} />
                  )}
                  {chosen && <span className="small muted">{where(chosen)} · {room(chosen)}</span>}
                  {chosen?.notes.map((n) => <span key={n} className="small">{n}</span>)}
                </>
              )}
              {other.length > 0 && (
                <details className="small">
                  <summary>{t("Not possible on this host: {count}", { count: other.length })}</summary>
                  <ul>{other.map((c) => <li key={key(c)}>{c.name} · {where(c)}: {c.reasons.join("; ")}</li>)}</ul>
                </details>
              )}
            </fieldset>
          )}
          {chosenSource?.names && (
            <label className="lbl">{t("Address or name clients use")}
              <input className="field mono" name="model-service-names" value={names} onChange={(e) => setNames(e.target.value)} />
              <span className="help">{t("It goes into the service's own certificate. Several are separated by commas.")}</span></label>
          )}
          {chosenSource && !chosenSource.connection && (
            <label className="lbl">{t("Address of its API")}
              <input className="field mono" name="model-service-url" value={url} onChange={(e) => setUrl(e.target.value)} />
              <span className="help">{t("OpenAI-compatible, at the host's address and port {port}. The adapter has no action connection, so OpsTend cannot ask the service where it is.", { port: chosenSource.port })}</span></label>
          )}
          {chosenSource?.context && (
            <label className="lbl">{t("Context window in tokens")}
              <input className="field" type="number" min={1024} name="model-service-context" placeholder={chosen?.context ? String(chosen.context) : ""} value={context} onChange={(e) => setContext(e.target.value)} />
              <span className="help">{t("Leave empty for the model's value in the table. A larger window needs more memory.")}</span></label>
          )}
        </>
      )}
      {source === "inference-gateway-remote" && (engines.length
        ? <p className="small">{t("The gateway connects every engine of the fleet: {engines}.", { engines: engines.map((e) => `${e.name} (${e.model_name}, ${e.host_name ?? e.host})`).join(", ") })}</p>
        : <div className="banner warn small" data-testid="gateway-without-engine">{t("No engine runs in the fleet yet. Without one the gateway can only answer through a subscription or cloud provider you add on its management page. To run a model on your own hardware, choose it above instead: the engine and the gateway are installed together.")}</div>)}
      {source !== "inference-gateway-remote" && <label className="chk"><input type="checkbox" name="model-service-use" checked={use} onChange={(e) => setUse(e.target.checked)} />{t("Zorec uses this model once it answers (AI is turned on; a model Zorec uses now stays as the fallback)")}</label>}
      {chosen && (chosen.size
        ? <p className="small muted">{t("The first start downloads {size} GB before the service answers. The job waits up to {wait} and shows how far the download is.", { size: gb(chosen.size), wait: chosen.wait })}</p>
        : <p className="small muted">{t("The job waits up to {wait} for the service to answer; it may download its model first.", { wait: chosen.wait })}</p>)}
      {chosenSource && <p className="small muted" style={{ overflowWrap: "anywhere" }}>{t("{name} {version}, image {image}. If the registry refuses it, the job says so and nothing is started.", { name: chosenSource.name, version: chosenSource.version, image: chosenSource.image ?? "–" })}</p>}
      <div><button className="btn primary" disabled={!chosen || !chosenSource}>{t("Prepare")}</button></div>
    </form>
  );
}
