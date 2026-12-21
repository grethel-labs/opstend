import { useEffect, useRef, useState } from "react";
import { api, type Job } from "../api";
import { Card, useJobFlow } from "../components/ui";
import { useCan, useData, useT } from "../lib";
import { ChangeBand } from "./ChangeBand";
import { AllAtOnce, History, WhereItLies } from "./ConfigAside";
import { ConfigRow } from "./ConfigRow";
import { activeJob, body, ended, NOTHING, pendingCount, pendingFromJob, visibleBlocks, type Pending } from "./model";
import type { ConfigState } from "./useConfig";
import type { BlockKind } from "./types";

/** The tab Settings and secrets of an application (docs/design-app-config.md). */
export function ConfigTab({ workload, adapter, jobs, state }: { workload: string; adapter: string; jobs: Job[]; state: ConfigState }) {
  const t = useT();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const back = `/apps/${workload}?tab=config`;
  const flow = useJobFlow(() => back);
  const [pending, setPending] = useState<Pending>(NOTHING);
  const [made, setMade] = useState<string | null>(null); // the job made on this page
  const [closed, setClosed] = useState<string | null>(null);
  const waiting = activeJob(jobs);
  const jobId = made ?? waiting?.id ?? null;
  const { data: read, reload: reloadJob } = useData<{ job: Job }>(jobId && jobId !== closed ? `/api/jobs/${jobId}` : null, ["job"]);
  const job = read?.job ?? null; // GET /api/jobs/{id} answers { job, events }
  const shownJob = job && job.id === jobId && jobId !== closed ? job : null;
  const settled = useRef<string | null>(null);

  // Events can be missed; while the job is under way it is also looked at every three seconds.
  useEffect(() => {
    if (!shownJob || ended(shownJob.state)) return;
    const timer = window.setInterval(reloadJob, 3000);
    return () => window.clearInterval(timer);
  }, [shownJob?.id, shownJob?.state, reloadJob]);

  // When the job is over: on success what was typed is what runs; otherwise the typed settings
  // stay marked to be corrected and applied again. Typed secrets are never kept longer than needed.
  useEffect(() => {
    if (!shownJob || !ended(shownJob.state) || settled.current === shownJob.id) return;
    settled.current = shownJob.id;
    setPending((p) => (shownJob.state === "succeeded" ? NOTHING : { ...p, secrets: {} }));
    state.reload();
  }, [shownJob?.id, shownJob?.state]);

  // A value that is now what runs is no longer a change (after a reload, or a change made elsewhere).
  useEffect(() => {
    const items = state.data?.blocks.flatMap((b) => b.items) ?? [];
    setPending((p) => {
      const settings = Object.fromEntries(Object.entries(p.settings).filter(([name, v]) => items.find((i) => i.name === name)?.value !== v));
      return Object.keys(settings).length === Object.keys(p.settings).length ? p : { ...p, settings };
    });
  }, [state.data]);

  const config = state.data;
  if (state.status === "error" && !config) return <div className="banner warn" role="alert">{state.error}</div>;
  if (!config) return null;

  const vaultOpen = config.openbao.state === "ready" || config.openbao.state === "none";
  const under = shownJob && !ended(shownJob.state) && shownJob.state !== "previewed";
  const fromJob = under ? pendingFromJob(shownJob) : [];
  const services = new Set(config.blocks.flatMap((b) => b.items.flatMap((i) => i.targets.map((x) => x.service).filter(Boolean))));
  const titles: Record<BlockKind, [string, string]> = {
    settings: [t("Settings"), t("Plain values. Everyone who may see the application sees them.")],
    secrets: [t("Secrets"), t("Kept in OpenBao. Their values never appear in jobs, logs or with Zorec. Showing one is recorded in the audit log.")],
    subscriptions: [t("Subscription credentials"), t("From the page Subscriptions: the person's entry first, then the household's, then OpenBao.")],
    services: [t("Connected services"), t("OpsTend passes their address and key on itself; there is nothing to enter here.")],
  };

  // What the band lists: a setting with its new and old value, a secret by its name only.
  const items = config.blocks.flatMap((b) => b.items);
  const shown = (v: unknown) => (v === true ? t("Yes") : v === false ? t("No") : v === null || v === undefined || v === "" ? "–" : String(v));
  const changes = [
    ...Object.entries(pending.settings).map(([name, v]) => {
      const it = items.find((i) => i.name === name);
      return t("{name}: {new} instead of {old}", { name: it?.label ?? name, new: shown(v), old: shown(it?.value) });
    }),
    ...Object.entries(pending.secrets).filter(([, v]) => v).map(([name]) => t("{name}: a new value", { name: items.find((i) => i.name === name)?.label ?? name })),
  ];

  function apply() {
    const sent = body(pending);
    void flow.start(async () => {
      const made = await api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/settings`, sent);
      setMade(made.id);
      setClosed(null);
      return made;
    });
  }
  function discard() {
    setPending(NOTHING);
    state.reload();
  }

  return (
    <div className="stack cfg">
      {state.error && <div className="banner warn" role="alert">{state.error}</div>}
      {config.openbao.state === "sealed" || config.openbao.state === "down" ? (
        <div className="banner warn" data-testid="cfg-openbao">
          {config.openbao.state === "sealed" ? t("OpenBao is sealed. Secrets wait until it is opened; settings can be changed.") : t("OpenBao cannot be reached. Secrets wait until it is back; settings can be changed.")}
        </div>
      ) : null}
      <ChangeBand count={pendingCount(pending)} changes={changes} job={shownJob} canApply={canAct && !under} busy={flow.busy}
        onApply={apply} onDiscard={discard} onClose={() => { setClosed(jobId); setMade(null); }} />
      <div className="cfg-layout">
        <div className="stack">
          {config.needs.length > 0 && (
            <Card title={t("Needs you")}>
              <ul className="stack small cfg-needs" data-testid="cfg-needs">{config.needs.map((n) => <li key={n.name}>{n.text}</li>)}</ul>
            </Card>
          )}
          {visibleBlocks(config).map((block) => (
            <Card key={block.kind} title={titles[block.kind][0]} sub={titles[block.kind][1]} flush>
              <div className="cfg-head" aria-hidden="true"><span>{t("Name")}</span><span>{t("Value")}</span><span>{t("Origin")}</span><span>{t("Goes to")}</span></div>
              <div className="cfg-rows">
                {block.items.map((item) => (
                  <ConfigRow key={item.name} workload={workload} item={item} canAct={canAct} isAdmin={isAdmin} vaultOpen={vaultOpen} locked={!!under}
                    withService={services.size > 1}
                    marked={item.name in pending.settings || pending.secrets[item.name] !== undefined || fromJob.includes(item.name)}
                    value={item.name in pending.settings ? pending.settings[item.name] : item.value}
                    typed={pending.secrets[item.name]}
                    onValue={(v) => setPending((p) => {
                      const settings = { ...p.settings };
                      if (v === item.value) delete settings[item.name]; else settings[item.name] = v;
                      return { ...p, settings };
                    })}
                    onTyped={(v) => setPending((p) => {
                      const secrets = { ...p.secrets };
                      if (v === undefined) delete secrets[item.name]; else secrets[item.name] = v;
                      return { ...p, secrets };
                    })} />
                ))}
              </div>
            </Card>
          ))}
        </div>
        <div className="stack">
          <WhereItLies config={config} />
          <History config={config} />
          {canAct && <AllAtOnce workload={workload} adapter={adapter} config={config} onImport={(s) => setPending((p) => ({ ...p, settings: { ...p.settings, ...s } }))} />}
        </div>
      </div>
      {flow.dialog}
    </div>
  );
}
