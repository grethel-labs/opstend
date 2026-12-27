import { useState } from "react";
import { api, type Job } from "../api";
import { Button, Choice, Field, Section, Switch, type ActionResult, Waits } from "../elements";
import { part } from "../pages/public/choices";
import { Warning } from "../pages/public/words";
import { useData, useLang, useT, useTn } from "../lib";

type Grant = { alias: string; chain: string[]; secrets: "refuse" | "redact"; ask_first: boolean };
type View = {
  applies: boolean; on: boolean; supported: boolean | null; reason: string; active: boolean; since: string | null; count: number; to: string[];
  apps: { id: string; name: string; grants: Grant[] }[];
  providers: { name: string; class: string; ready: boolean; models: string[] }[];
  waiting: { app: string; name: string; alias: string }[];
  last_recovery_minutes: number | null;
};

const ID = "public/emergency";

/** On the page of an AI gateway: which applications may be answered by a provider while the local models are not available. */
export function EmergencyPath({ workload, canAct, isAdmin, onStart }: { workload: string; canAct: boolean; isAdmin: boolean; onStart: (create: () => Promise<Job>) => Promise<ActionResult> }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, reload, waiting } = useData<View>(`/api/workloads/${encodeURIComponent(workload)}/emergency`, ["job", "incidents"]);
  const [app, setApp] = useState("");
  const [alias, setAlias] = useState("local:high");
  const [chain, setChain] = useState<string[]>([]);
  const [redact, setRedact] = useState(false);
  const [askFirst, setAskFirst] = useState(false);
  const [error, setError] = useState("");
  if (!data?.applies) return <Waits on={waiting} />;
  const base = `/api/workloads/${encodeURIComponent(workload)}/emergency`;
  const chosen = app || data.apps[0]?.id;
  const models = data.providers.filter((p) => p.ready).flatMap((p) => p.models.map((id) => ({ id, class: p.class })));
  // What a person decides here takes effect at once: the click is the confirmation.
  const now = (call: Promise<unknown>): Promise<ActionResult> => call.then(
    (): ActionResult => { setError(""); reload(); return { ok: true, waits: "confirmation" }; },
    (e: Error): ActionResult => { setError(e.message); return { ok: false, reason: e.message }; });
  const allow = () => onStart(() => api.post<Job>(base, { app: chosen, alias, chain, secrets: redact ? "redact" : "refuse", ask_first: askFirst }));
  return (
    <Section id={ID} name={t("Emergency path")} sub={t("While the local models are not available, applications you allow can be answered by a provider. Only requests they mark as shareable, text only, within a budget. Everything else gets an error.")}>
      <div className="stack small" data-testid="emergency">
        {data.reason && <Warning id={`${ID}/reason`} name={t("Emergency path")} said={data.reason} />}
        {error && <Warning id={`${ID}/problem`} name={t("That did not work")} said={error} alert />}
        {!data.on && <Warning id={`${ID}/off`} name={t("Emergency path")} said={t("Switched off for every application.")} />}
        {data.active && data.since && <Warning id={`${ID}/in-use`} name={t("Emergency path")} said={tn("In use since {time}: {count} request answered by a provider.", "In use since {time}: {count} requests answered by a provider.", data.count, { count: data.count, time: new Date(data.since).toLocaleTimeString(lang, { timeStyle: "short" }) })} />}
        {data.last_recovery_minutes != null && <div className="small" role="status">{tn(
          "The local models are available again. The gateway used its emergency path for {minutes} minute.",
          "The local models are available again. The gateway used its emergency path for {minutes} minutes.",
          data.last_recovery_minutes, { minutes: data.last_recovery_minutes },
        )}</div>}
        {data.waiting.map((w) => (
          <div key={`${w.app} ${w.alias}`} className="row between"><span>{t("{name} waits for your approval for {alias}.", { name: w.name, alias: w.alias })}</span>
            {isAdmin && <Button id={`${ID}/approve/${part(w.app)}/${part(w.alias)}`} name={t("Approve for this outage")} small look="primary" effect="change" by="person" call="POST /api/workloads/{}/emergency/approve"
              onPress={() => now(api.post(`${base}/approve`, { app: w.app, alias: w.alias, since: data.since ?? "" }))} />}</div>
        ))}
        {data.apps.length === 0 && <span className="muted">{t("No application uses this gateway with a key of its own yet.")}</span>}
        {data.apps.map((a) => (
          <div key={a.id} className="stack">
            <b>{a.name}</b>
            {a.grants.length === 0 && <span className="muted">{t("Not allowed: it gets errors while the local models are not available.")}</span>}
            {a.grants.map((g) => (
              <div key={g.alias} className="row between">
                <span>{g.alias} → {g.chain.join(", ")}{g.ask_first ? ` · ${t("asks first")}` : ""}{g.secrets === "redact" ? ` · ${t("removes recognised secrets")}` : ""}</span>
                {canAct && <Button id={`${ID}/remove/${part(a.id)}/${part(g.alias)}`} name={t("Take away")} small effect="change" call="POST /api/workloads/{}/emergency/remove"
                  onPress={() => onStart(() => api.post<Job>(`${base}/remove`, { app: a.id, alias: g.alias }))} />}
              </div>
            ))}
          </div>
        ))}
        {canAct && data.supported && data.apps.length > 0 && (
          <fieldset className="stack public-set">
            <legend>{t("Allow an application")}</legend>
            <Choice id={`${ID}/app`} name={t("Application")} value={chosen ?? ""} onChange={setApp} options={data.apps.map((a) => ({ value: a.id, name: a.name }))} />
            <Field id={`${ID}/alias`} name={t("The local model name it asks for")} value={alias} onChange={setAlias} />
            {models.length === 0 && <span className="muted">{t("No provider is connected in the gateway yet: sign in or add a connection there first.")}</span>}
            {models.map((m) => (
              <Switch key={m.id} id={`${ID}/model/${part(m.id)}`} name={m.id} on={chain.includes(m.id)} onChange={(on) => setChain(on ? [...chain, m.id] : chain.filter((x) => x !== m.id))}>
                <span>{m.id} <span className="muted">{m.class === "subscription" ? t("subscription") : t("cloud")}</span></span>
              </Switch>
            ))}
            {chain.length > 1 && <span className="muted">{t("Tried in this order: {chain}", { chain: chain.join(", ") })}</span>}
            <Switch id={`${ID}/ask-first`} name={t("Ask me at every outage before it starts")} on={askFirst} onChange={setAskFirst} />
            <Switch id={`${ID}/redact`} name={t("Remove recognised passwords and keys instead of refusing the request")} on={redact} onChange={setRedact} />
            <div><Button id={`${ID}/allow`} name={t("Create preview")} look="primary" effect="change" call="POST /api/workloads/{}/emergency"
              disabled={(!chain.length || !alias.startsWith("local:")) && t("Name a local model and choose who answers for it.")} onPress={allow} /></div>
          </fieldset>
        )}
        {canAct && (data.on
          ? <div><Button id={`${ID}/switch`} name={t("Switch off every emergency path")} small look="danger" effect="change" by="person" call="POST /api/emergency/switch" onPress={() => now(api.post("/api/emergency/switch", { on: false }))} /></div>
          : isAdmin && <div><Button id={`${ID}/switch`} name={t("Switch the emergency path on again")} small effect="change" by="person" call="POST /api/emergency/switch" onPress={() => now(api.post("/api/emergency/switch", { on: true }))} /></div>)}
      </div>
    </Section>
  );
}
