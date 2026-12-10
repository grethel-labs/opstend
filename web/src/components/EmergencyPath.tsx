import { useState } from "react";
import { api, type Job } from "../api";
import { useData, useLang, useT, useTn } from "../lib";
import { Card } from "./ui";

type Grant = { alias: string; chain: string[]; secrets: "refuse" | "redact"; ask_first: boolean };
type View = {
  applies: boolean; on: boolean; supported: boolean | null; reason: string; active: boolean; since: string | null; count: number; to: string[];
  apps: { id: string; name: string; grants: Grant[] }[];
  providers: { name: string; class: string; ready: boolean; models: string[] }[];
  waiting: { app: string; name: string; alias: string }[];
  last_recovery_minutes: number | null;
};

/** On the page of an AI gateway: which applications may be answered by a provider while the local models are not available. */
export function EmergencyPath({ workload, canAct, isAdmin, onStart }: { workload: string; canAct: boolean; isAdmin: boolean; onStart: (create: () => Promise<Job>) => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, reload } = useData<View>(`/api/workloads/${encodeURIComponent(workload)}/emergency`, ["job", "incidents"]);
  const [app, setApp] = useState("");
  const [alias, setAlias] = useState("local:high");
  const [chain, setChain] = useState<string[]>([]);
  const [redact, setRedact] = useState(false);
  const [askFirst, setAskFirst] = useState(false);
  const [error, setError] = useState("");
  if (!data?.applies) return null;
  const base = `/api/workloads/${encodeURIComponent(workload)}/emergency`;
  const chosen = app || data.apps[0]?.id;
  const models = data.providers.filter((p) => p.ready).flatMap((p) => p.models.map((id) => ({ id, class: p.class })));
  const now = (call: Promise<unknown>) => call.then(() => { setError(""); reload(); }, (e: Error) => setError(e.message));
  const allow = () => onStart(() => api.post<Job>(base, { app: chosen, alias, chain, secrets: redact ? "redact" : "refuse", ask_first: askFirst }));
  return (
    <Card title={t("Emergency path")} sub={t("While the local models are not available, applications you allow can be answered by a provider. Only requests they mark as shareable, text only, within a budget. Everything else gets an error.")}>
      <div className="stack small" data-testid="emergency">
        {data.reason && <div className="banner warn">{data.reason}</div>}
        {error && <div className="banner warn">{error}</div>}
        {!data.on && <div className="banner warn">{t("Switched off for every application.")}</div>}
        {data.active && data.since && <div className="banner warn">{tn("In use since {time}: {count} request answered by a provider.", "In use since {time}: {count} requests answered by a provider.", data.count, { count: data.count, time: new Date(data.since).toLocaleTimeString(lang, { timeStyle: "short" }) })}</div>}
        {data.last_recovery_minutes != null && <div className="small" role="status">{tn(
          "The local models are available again. The gateway used its emergency path for {minutes} minute.",
          "The local models are available again. The gateway used its emergency path for {minutes} minutes.",
          data.last_recovery_minutes, { minutes: data.last_recovery_minutes },
        )}</div>}
        {data.waiting.map((w) => (
          <div key={`${w.app} ${w.alias}`} className="row between"><span>{t("{name} waits for your approval for {alias}.", { name: w.name, alias: w.alias })}</span>
            {isAdmin && <button className="btn small primary" onClick={() => now(api.post(`${base}/approve`, { app: w.app, alias: w.alias, since: data.since ?? "" }))}>{t("Approve for this outage")}</button>}</div>
        ))}
        {data.apps.length === 0 && <span className="muted">{t("No application uses this gateway with a key of its own yet.")}</span>}
        {data.apps.map((a) => (
          <div key={a.id} className="stack">
            <b>{a.name}</b>
            {a.grants.length === 0 && <span className="muted">{t("Not allowed: it gets errors while the local models are not available.")}</span>}
            {a.grants.map((g) => (
              <div key={g.alias} className="row between">
                <span>{g.alias} → {g.chain.join(", ")}{g.ask_first ? ` · ${t("asks first")}` : ""}{g.secrets === "redact" ? ` · ${t("removes recognised secrets")}` : ""}</span>
                {canAct && <button className="btn small" onClick={() => onStart(() => api.post<Job>(`${base}/remove`, { app: a.id, alias: g.alias }))}>{t("Take away")}</button>}
              </div>
            ))}
          </div>
        ))}
        {canAct && data.supported && data.apps.length > 0 && (
          <fieldset className="stack">
            <legend>{t("Allow an application")}</legend>
            <label className="lbl">{t("Application")}
              <select className="field" value={chosen} onChange={(e) => setApp(e.target.value)}>
                {data.apps.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select></label>
            <label className="lbl">{t("The local model name it asks for")}
              <input className="field" value={alias} onChange={(e) => setAlias(e.target.value)} /></label>
            {models.length === 0 && <span className="muted">{t("No provider is connected in the gateway yet: sign in or add a connection there first.")}</span>}
            {models.map((m) => (
              <label key={m.id} className="row"><input type="checkbox" checked={chain.includes(m.id)} onChange={(e) => setChain(e.target.checked ? [...chain, m.id] : chain.filter((x) => x !== m.id))} />
                <span>{m.id} <span className="muted">{m.class === "subscription" ? t("subscription") : t("cloud")}</span></span></label>
            ))}
            {chain.length > 1 && <span className="muted">{t("Tried in this order: {chain}", { chain: chain.join(", ") })}</span>}
            <label className="row"><input type="checkbox" checked={askFirst} onChange={(e) => setAskFirst(e.target.checked)} /><span>{t("Ask me at every outage before it starts")}</span></label>
            <label className="row"><input type="checkbox" checked={redact} onChange={(e) => setRedact(e.target.checked)} /><span>{t("Remove recognised passwords and keys instead of refusing the request")}</span></label>
            <button className="btn primary" disabled={!chain.length || !alias.startsWith("local:")} onClick={allow}>{t("Create preview")}</button>
          </fieldset>
        )}
        {canAct && (data.on
          ? <button className="btn danger small" onClick={() => now(api.post("/api/emergency/switch", { on: false }))}>{t("Switch off every emergency path")}</button>
          : isAdmin && <button className="btn small" onClick={() => now(api.post("/api/emergency/switch", { on: true }))}>{t("Switch the emergency path on again")}</button>)}
      </div>
    </Card>
  );
}
