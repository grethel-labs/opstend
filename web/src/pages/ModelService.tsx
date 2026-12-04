import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Card, Loading, useJobFlow } from "../components/ui";
import { href, useData, useT } from "../lib";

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
};
type Choice = {
  adapter: string; model: string; name: string; purpose: string; gpu: boolean; size: number;
  needs_memory_mb: number; memory_mb: number; cpus: number; free_memory_mb: number;
  context: number | null; tools: boolean; fits: boolean; reasons: string[]; notes: string[];
  wait: string; preselected: boolean;
};
type Choices = { host: string; gpu: HostChoice["gpu"]; names: string; choices: Choice[] };

const key = (c: Choice) => `${c.adapter}/${c.model}`;
const gb = (bytes: number) => (bytes / 1e9).toFixed(1);

/** The model service OpsTend runs for Zorec: set up in one job, and back in one job. */
export function ModelService() {
  const t = useT();
  const { data, error } = useData<State>("/api/model-service", ["job", "zorec.settings"]);
  const flow = useJobFlow();
  if (error) return <div className="banner warn">{error}</div>;
  if (!data) return <Loading />;
  const app = data.application;
  return (
    <Card title={t("Model service run by OpsTend")} sub={t("A language model on a machine of yours, installed from the adapter that ships with OpsTend. Nothing leaves your network, and Zorec works the same as with any other model server.")}>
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
          <RunForm hosts={data.hosts} release={data.release} start={flow.start} />
        )}
      </div>
      {flow.dialog}
    </Card>
  );
}

function RunForm({ hosts, release, start }: { hosts: HostChoice[]; release: string; start: (create: () => Promise<Job>) => void }) {
  const t = useT();
  const [host, setHost] = useState(hosts[0]?.id ?? "");
  const { data } = useData<Choices>(host ? `/api/model-service/choices?host=${encodeURIComponent(host)}` : null, []);
  const [picked, setPicked] = useState("");
  const [names, setNames] = useState("");
  const [context, setContext] = useState("");
  const [use, setUse] = useState(true);

  useEffect(() => {
    if (!data) return;
    setPicked(key(data.choices.find((c) => c.preselected) ?? data.choices.find((c) => c.fits && c.purpose !== "test") ?? { adapter: "", model: "" } as Choice));
    setNames(data.names);
  }, [data]);

  if (!hosts.length) return <p className="small muted">{t("No Linux host with Podman yet.")}</p>;
  const choices = data?.choices ?? [];
  const usable = choices.filter((c) => c.fits);
  const other = choices.filter((c) => !c.fits);
  const chosen = choices.find((c) => key(c) === picked && c.fits);

  return (
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      if (!chosen) return;
      start(() => api.post<Job>("/api/model-service", { host, adapter: chosen.adapter, model: chosen.model, names, context: context ? Number(context) : null, use }));
    }}>
      <label className="lbl">{t("Host")}
        <select className="field" name="model-service-host" value={host} onChange={(e) => setHost(e.target.value)}>
          {hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select></label>
      {!data ? <Loading /> : (
        <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
          <legend className="lbl">{t("Model")}</legend>
          {usable.length === 0 && <p className="small muted">{t("No model of the service fits on this host.")}</p>}
          {usable.map((c) => (
            <label key={key(c)} className="chk" style={{ alignItems: "flex-start" }}>
              <input type="radio" name="model-service-model" value={key(c)} checked={picked === key(c)} onChange={() => setPicked(key(c))} />
              <span className="stack" style={{ gap: 2 }}>
                <span><b>{c.name}</b> · {c.gpu ? t("on the GPU") : t("on the CPU")}</span>
                <span className="small muted">{t("{size} GB download, reserves {memory} MB memory and {cpus} CPUs", { size: gb(c.size), memory: c.memory_mb, cpus: c.cpus })}</span>
                {c.notes.map((n) => <span key={n} className="small">{n}</span>)}
              </span>
            </label>
          ))}
          {other.length > 0 && (
            <details className="small">
              <summary>{t("Not possible on this host: {count}", { count: other.length })}</summary>
              <ul>{other.map((c) => <li key={key(c)}>{c.name} · {c.gpu ? t("on the GPU") : t("on the CPU")}: {c.reasons.join("; ")}</li>)}</ul>
            </details>
          )}
        </fieldset>
      )}
      <label className="lbl">{t("Address or name clients use")}
        <input className="field mono" name="model-service-names" value={names} onChange={(e) => setNames(e.target.value)} />
        <span className="help">{t("It goes into the service's own certificate. Several are separated by commas.")}</span></label>
      <label className="lbl">{t("Context window in tokens")}
        <input className="field" type="number" min={1024} name="model-service-context" placeholder={chosen?.context ? String(chosen.context) : ""} value={context} onChange={(e) => setContext(e.target.value)} />
        <span className="help">{t("Leave empty for the model's value in the table. A larger window needs more memory.")}</span></label>
      <label className="chk"><input type="checkbox" name="model-service-use" checked={use} onChange={(e) => setUse(e.target.checked)} />{t("Zorec uses this model once it answers (AI is turned on; a model Zorec uses now stays as the fallback)")}</label>
      {chosen && <p className="small muted">{t("The first start downloads {size} GB before the service answers. The job waits up to {wait} and shows how far the download is.", { size: gb(chosen.size), wait: chosen.wait })}</p>}
      <p className="small muted">{t("Release {release} of the service, with its model table. Its image comes from ghcr.io; if the registry refuses it, the job says so and nothing is started.", { release })}</p>
      <div><button className="btn primary" disabled={!chosen}>{t("Prepare")}</button></div>
    </form>
  );
}
