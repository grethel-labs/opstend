import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Field, Link, Section, Switch, type ActionResult } from "../elements";
import { useData, useT, useTn } from "../lib";
import { Flow, type Stage } from "../look/drawings";
import { InferenceCards, ModelTable, SetupForm, type EngineCard, type GatewayCard, type Start } from "./Inference";
import "./ai.css";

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
  const intro = t("Choose a model that fits a host: OpsTend installs an engine for it and the AI gateway, connects them and lets Zorec use it, in one job.");
  // With nothing running yet there is nothing to show above the choice.
  const runs = Boolean(app || data.engines?.length || data.gateway);
  if (guided) return (
    <div className="stack" data-testid="model-service">
      {runs && (
        <Section id="models/inference" name="Inference" sub={intro}>
          <AnswersWay data={data} />
          <InferenceCards engines={data.engines ?? []} gateway={data.gateway ?? null} />
          {app && <Status data={data} start={flow.start} />}
        </Section>
      )}
      {(data.engines?.length ?? 0) > 0 && <ModelTable start={flow.start} />}
      {data.not_installable ? <div className="banner warn small">{data.not_installable}</div> : (
        <Section id="models/choose" name={data.engines?.length || app ? t("Add a model") : t("Choose a model")} sub={runs ? undefined : intro}>
          <SetupForm hosts={data.hosts} start={flow.start} />
          {!app && (
            <details className="small ai-more">
              <summary>{t("Other ways: the AI gateway alone, or engine and gateway in one application")}</summary>
              <RunForm hosts={data.hosts} start={flow.start} guided engines={data.engines ?? []} />
            </details>
          )}
        </Section>
      )}
      {flow.dialog}
    </div>
  );
  return (
    <div data-testid="model-service">
      <Section id="models/service" name={t("Model service run by OpsTend")} sub={t("OpsTend runs the service on your host. A gateway can also connect to providers you configure.")}>
        {app ? (
          <>
            <AnswersWay data={data} />
            <div className="row between">
              <Link id="models/service/application" name={`${app.name}${app.host_name ? ` · ${app.host_name}` : ""}`} to={`/apps/${app.id}`} />
              {app.model && <span className="mono small ai-long">{app.model}</span>}
            </div>
            <Status data={data} start={flow.start} quiet />
          </>
        ) : data.not_installable ? (
          <div className="banner warn small">{data.not_installable}</div>
        ) : (
          <RunForm hosts={data.hosts} start={flow.start} guided={false} engines={data.engines ?? []} />
        )}
      </Section>
      {flow.dialog}
    </div>
  );
}

/** Who answers whom: Zorec, the gateway or the service he asks, and the engines behind it. */
function AnswersWay({ data }: { data: State }) {
  const t = useT();
  const app = data.application;
  const engines = data.engines ?? [];
  const link = (key: string, id: string) => ({ id: `models/way/${encodeURIComponent(key)}`, path: `/apps/${id}` });
  const stages: Stage[] = [];
  const front = data.gateway ?? (engines.length ? null : app);
  if (front) stages.push({ things: [{ key: "front", name: front.name, note: front.host_name ?? undefined, to: link("front", front.id) }] });
  if (engines.length) stages.push({
    by: stages.length ? t("asks") : undefined,
    things: engines.map((e) => ({
      key: e.id, name: e.name, note: [e.model_name, e.host_name ?? e.host].filter(Boolean).join(" · "), to: link(e.id, e.id),
      ...(data.gateway && !e.connected ? { state: { tone: "warn" as const, word: t("not connected to the gateway yet") } } : {}),
    })),
  });
  if (!stages.length) return null;
  // Only what Zorec really asks is drawn leading from him.
  if (data.active) stages.splice(0, 0, { things: [{ key: "zorec", name: "Zorec", ...(data.enabled ? {} : { state: { tone: "plain" as const, word: t("AI is off") } }) }] });
  if (data.active && stages[1]) stages[1] = { ...stages[1], by: t("asks") };
  return <Flow stages={stages} label={t("Way of a question: {way}", { way: stages.map((s) => s.things.map((thing) => thing.name).join(", ")).join(" → ") })} />;
}

/** The model service Zorec uses now: whether it answers, and the way back. `quiet` leaves out
 *  the model, which already stands above. */
function Status({ data, start, quiet = false }: { data: State; start: Start; quiet?: boolean }) {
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
          {!quiet && data.managed?.model && <span className="mono small"> {data.managed.model}</span>}
        </p>
      )}
      <div className="row">
        {!data.connected && app.state === "running" && (
          <Button id="models/service/connect" name={t("Connect to Zorec")} look="primary" effect="change" call="POST /api/model-service/connect"
            onPress={() => start(() => api.post<Job>("/api/model-service/connect", {}))} />
        )}
        <Button id="models/service/stop" name={t("Stop running the model service")} effect="change" call="DELETE /api/model-service"
          onPress={() => start(() => api.del<Job>("/api/model-service"))} />
      </div>
    </>
  );
}

function RunForm({ hosts, start, guided, engines }: { hosts: HostChoice[]; start: Start; guided: boolean; engines: EngineCard[] }) {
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

  const prepare = async (): Promise<ActionResult> => {
    if (!chosen || !chosenSource) return { ok: false, reason: t("Choose a model") };
    return start(() => api.post<Job>("/api/model-service", {
      host, adapter: chosenSource.id, model: listed ? chosen.model : (chosenSource.model === "text" ? modelText : ""),
      names: chosenSource.names ? names : "", context: chosenSource.context && context ? Number(context) : null,
      url: chosenSource.connection ? "" : url, use,
    }));
  };
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
      <Choice id="models/run/host" name={t("Host")} field="model-service-host" value={host} onChange={setHost} options={hosts.map((h) => ({ value: h.id, name: h.name }))} />
      {!data ? <Loading /> : (
        <>
          {guided ? (
            <>
              <Choice id="models/run/location" name={t("Where will the models run?")} look="list" field="inference-location" value={source} onChange={(v) => pick(data, v)}
                options={usableSources.map((a) => ({ value: a.id, name: locations[a.id] }))} />
              <p className="small muted">{t("You can add external providers in the gateway after installation.")}</p>
            </>
          ) : (
            <Choice id="models/run/service" name={t("Service")} field="model-service-adapter" value={source} onChange={(v) => pick(data, v)}
              options={usableSources.map((a) => ({ value: a.id, name: `${a.name} ${a.version}${a.gpu ? ` · ${t("on the GPU")}` : ""}` }))}
              help={t("The model service of grethel-labs is the default; an adapter of your own that provides an AI model and meets OpsTend's contract can be chosen too.")} />
          )}
          {refused.length > 0 && (
            <details className="small ai-more">
              <summary>{t("Cannot run as Zorec's model: {count}", { count: refused.length })}</summary>
              <ul>{refused.map((a) => <li key={a.id}><b>{a.name}</b>: {a.missing.join(" ")}</li>)}</ul>
            </details>
          )}
          {chosenSource && (
            <>
              {usable.length === 0 && <p className="small muted">{t("No model of the service fits on this host.")}</p>}
              {listed ? usable.length > 0 && (
                <Choice id="models/run/model" name={t("Model")} look="list" field="model-service-model" value={picked} onChange={setPicked}
                  options={usable.map((c) => ({
                    value: key(c), name: `${c.name} · ${where(c)}`,
                    help: <span className="ai-help"><span>{room(c)}</span>{c.notes.map((n) => <span key={n}>{n}</span>)}</span>,
                  }))} />
              ) : (
                <>
                  {chosenSource.model === "text"
                    ? <Field id="models/run/model-text" name={t("Model")} field="model-service-model-text" mono value={modelText} onChange={setModelText} />
                    : <b className="small">{t("Model")}</b>}
                  {chosen && <span className="small muted">{where(chosen)} · {room(chosen)}</span>}
                  {chosen?.notes.map((n) => <span key={n} className="small">{n}</span>)}
                </>
              )}
              {other.length > 0 && (
                <details className="small ai-more">
                  <summary>{t("Not possible on this host: {count}", { count: other.length })}</summary>
                  <ul>{other.map((c) => <li key={key(c)}>{c.name} · {where(c)}: {c.reasons.join("; ")}</li>)}</ul>
                </details>
              )}
            </>
          )}
          {chosenSource?.names && (
            <Field id="models/run/names" name={t("Address or name clients use")} field="model-service-names" mono value={names} onChange={setNames}
              help={t("It goes into the service's own certificate. Several are separated by commas.")} />
          )}
          {chosenSource && !chosenSource.connection && (
            <Field id="models/run/url" name={t("Address of its API")} field="model-service-url" mono value={url} onChange={setUrl}
              help={t("OpenAI-compatible, at the host's address and port {port}. The adapter has no action connection, so OpsTend cannot ask the service where it is.", { port: chosenSource.port })} />
          )}
          {chosenSource?.context && (
            <Field id="models/run/context" name={t("Context window in tokens")} type="number" min={1024} field="model-service-context" value={context} onChange={setContext}
              placeholder={chosen?.context ? String(chosen.context) : ""} help={t("Leave empty for the model's value in the table. A larger window needs more memory.")} />
          )}
        </>
      )}
      {source === "inference-gateway-remote" && (engines.length
        ? <p className="small">{t("The gateway connects every engine of the fleet: {engines}.", { engines: engines.map((e) => `${e.name} (${e.model_name}, ${e.host_name ?? e.host})`).join(", ") })}</p>
        : <div className="banner warn small" data-testid="gateway-without-engine">{t("No engine runs in the fleet yet. Without one the gateway can only answer through a subscription or cloud provider you add on its management page. To run a model on your own hardware, choose it above instead: the engine and the gateway are installed together.")}</div>)}
      {source !== "inference-gateway-remote" && <Switch id="models/run/use" name={t("Zorec uses this model once it answers (AI is turned on; a model Zorec uses now stays as the fallback)")} field="model-service-use" on={use} onChange={setUse} />}
      {chosen && (chosen.size
        ? <p className="small muted">{t("The first start downloads {size} GB before the service answers. The job waits up to {wait} and shows how far the download is.", { size: gb(chosen.size), wait: chosen.wait })}</p>
        : <p className="small muted">{t("The job waits up to {wait} for the service to answer; it may download its model first.", { wait: chosen.wait })}</p>)}
      {chosenSource && <p className="small muted ai-long">{t("{name} {version}, image {image}. If the registry refuses it, the job says so and nothing is started.", { name: chosenSource.name, version: chosenSource.version, image: chosenSource.image ?? "–" })}</p>}
      <div><Button id="models/run/prepare" name={t("Prepare")} look="primary" effect="change" submit call="POST /api/model-service"
        disabled={(!chosen || !chosenSource) && t("Choose a model")} onPress={prepare} /></div>
    </form>
  );
}
