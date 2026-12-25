import { useEffect, useRef, useState } from "react";
import { api, ApiError, type Job } from "../api";
import { useJobFlow } from "../components/jobFlow";
import { LeaveGuard, Link, List, Section, Text, useHold, type ActionResult } from "../elements";
import { useCan, useData, useT, useTn } from "../lib";
import { ChangeBand } from "./ChangeBand";
import { AllAtOnce, History, WhereItLies } from "./ConfigAside";
import { ConfigRow } from "./ConfigRow";
import { Where } from "./Where";
import "./config.css";
import { activeJob, body, ended, NOTHING, pendingCount, pendingFromJob, visibleBlocks, type Pending } from "./model";
import type { ConfigState } from "./useConfig";
import type { BlockKind } from "./types";
import type { Subscriptions } from "../subscriptions/model";
import { TYPED, useHolderLabel } from "./Binding";

/** The tab Settings and secrets of an application (docs/design-app-config.md). */
export function ConfigTab({ workload, adapter, jobs, state }: { workload: string; adapter: string; jobs: Job[]; state: ConfigState }) {
  const t = useT();
  const tn = useTn();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const back = `/apps/${encodeURIComponent(workload)}?tab=config`;
  const flow = useJobFlow(() => back);
  const [pending, setPending] = useState<Pending>(NOTHING);
  const [made, setMade] = useState<string | null>(null); // the job made on this page
  const [sent, setSent] = useState<{ values: Pending; job: string } | null>(null); // what that job carries
  const [closed, setClosed] = useState<string | null>(null);
  const waiting = activeJob(jobs);
  const jobId = made ?? waiting?.id ?? null;
  const { data: read, reload: reloadJob } = useData<{ job: Job }>(jobId && jobId !== closed ? `/api/jobs/${jobId}` : null, ["job"]);
  const job = read?.job ?? null; // GET /api/jobs/{id} answers { job, events }
  const shownJob = job && job.id === jobId && jobId !== closed ? job : null;
  const settled = useRef<string | null>(null);
  const holderLabel = useHolderLabel();
  const bindsAny = !!state.data?.blocks.some((b) => b.items.some((i) => i.subscription));
  // Who has an entry for each service, as far as this person may see (household and themselves, an administrator everybody).
  const { data: subs } = useData<Subscriptions>(bindsAny ? "/api/subscriptions" : null, []);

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

  useHold(state.status === "loading");
  const serviceOf = (id: string) => subs?.services.find((x) => x.id === id);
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
    subscriptions: [t("Subscription credentials"), subs && !subs.vault.connected
      ? t("Looked up in OpenBao, the person's entry before the household's.")
      : t("Looked up in the password manager first, then in OpenBao; in each, the person's entry before the household's.")],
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
    ...Object.entries(pending.subscriptions).map(([service, holder]) => {
      const was = items.find((i) => i.subscription?.service === service)?.subscription?.bound_to ?? TYPED;
      const mine = (h: string) => !!serviceOf(service)?.holders.some((x) => x.holder === h && x.mine);
      return t("{name}: {new} instead of {old}", { name: serviceOf(service)?.name ?? service, new: holderLabel(holder, mine(holder)), old: holderLabel(was, mine(was)) });
    }),
  ];

  function apply(): Promise<ActionResult> {
    const sent = body(pending);
    return flow.start(async () => {
      try {
        const made = await api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/settings`, sent);
        setMade(made.id);
        setSent({ values: pending, job: made.id });
        setClosed(null);
        return made;
      } catch (e) {
        // 503: a source cannot be read now; 403: a person's entry that is not one's own; 422: typed for a bound setting.
        if (e instanceof ApiError && [403, 422, 503].includes(e.status)) throw new Error(`${e.message} ${t("Nothing was changed.")}`);
        throw e;
      }
    });
  }
  function take(): Promise<ActionResult> {
    return flow.start(async () => {
      const made = await api.post<{ job: string }>(`/api/subscriptions/follow/${encodeURIComponent(workload)}`, {});
      setMade(made.job);
      setClosed(null);
      state.reload();
      return (await api.get<{ job: Job }>(`/api/jobs/${encodeURIComponent(made.job)}`)).job;
    });
  }
  function bind(service: string, holder: string) {
    const names = items.filter((i) => i.subscription?.service === service).map((i) => i.name);
    const was = items.find((i) => i.subscription?.service === service)?.subscription?.bound_to;
    setPending((p) => {
      const subscriptions = { ...p.subscriptions };
      if (holder === was) delete subscriptions[service]; else subscriptions[service] = holder;
      const secrets = { ...p.secrets };
      for (const n of names) {
        if (holder === TYPED && was !== TYPED) secrets[n] = secrets[n] ?? "";
        else if (holder !== TYPED) delete secrets[n];
      }
      return { ...p, subscriptions, secrets };
    });
  }
  function discard() {
    setPending(NOTHING);
    state.reload();
  }

  // Leaving would lose what is typed and in no job. A job that was only previewed waits for
  // nobody, so it counts as lost too; going to that job's own page keeps it in view.
  const inJob = sent?.values === pending ? sent.job : null;
  const lost = inJob && shownJob?.id === inJob && shownJob.state !== "previewed" ? 0 : pendingCount(pending);
  function stays(hash: string) {
    const [path, query] = hash.replace(/^#/, "").split("?");
    if (inJob && path === `/jobs/${inJob}`) return true;
    // Compared as written, never decoded: a broken "%" in a typed address must not throw while drawing.
    const here = path === `/apps/${workload}` || path === `/apps/${encodeURIComponent(workload)}`;
    return here && new URLSearchParams(query).get("tab") === "config";
  }

  const blocks = visibleBlocks(config);
  const rows = blocks.flatMap((b) => b.items.map((item) => ({ item, id: `config/${b.kind}/${item.name}` })));
  const here = (el: string) => `${back}&el=${el}`;
  return (
    <div className="stack cfg">
      {state.error && <div className="banner warn" role="alert">{state.error}</div>}
      {config.openbao.state === "sealed" || config.openbao.state === "down" ? (
        <Text id="config/openbao" name="OpenBao" data-testid="cfg-openbao">
          <div className="banner warn">{config.openbao.state === "sealed" ? t("OpenBao is sealed. Secrets wait until it is opened; settings can be changed.") : t("OpenBao cannot be reached. Secrets wait until it is back; settings can be changed.")}</div>
        </Text>
      ) : null}
      {config.needs.length > 0 && (
        <div className="cfg-note-box">
          <Section id="config/needs" name={t("Needs you")}>
            <List id="config/needs/list" name={t("Needs you")} data-testid="cfg-needs" items={config.needs} idOf={(n) => n.name} nameOf={(n) => n.text}>
              {(n) => {
                const at = rows.find((r) => r.item.name === n.name);
                return <>{n.text}{at && <Link id={`config/needs/list/${n.name}/open`} name={t("Open")} to={here(at.id)} />}</>;
              }}
            </List>
          </Section>
        </div>
      )}
      <Where application={workload} blocks={blocks} />
      {blocks.length > 1 && (
        <nav className="row cfg-jump" aria-label={t("Jump to")}>
          {blocks.map((block) => <Link key={block.kind} id={`config/jump/${block.kind}`} name={titles[block.kind][0]} look="plain" small to={here(`config/${block.kind}`)} />)}
        </nav>
      )}
      <div className="cfg-layout">
        <div className="stack">
          {blocks.map((block) => (
            <Section key={block.kind} id={`config/${block.kind}`} name={titles[block.kind][0]} sub={titles[block.kind][1]}>
              {block.items.map((item) => (
                <ConfigRow key={item.name} id={`config/${block.kind}/${item.name}`} workload={workload} item={item} canAct={canAct} isAdmin={isAdmin} vaultOpen={vaultOpen} locked={!!under}
                  withService={services.size > 1}
                  marked={item.name in pending.settings || pending.secrets[item.name] !== undefined || fromJob.includes(item.name)
                    || (!!item.subscription && item.subscription.service in pending.subscriptions)}
                  service={item.subscription ? serviceOf(item.subscription.service) : undefined}
                  bound={item.subscription ? pending.subscriptions[item.subscription.service] : undefined}
                  onBind={item.subscription ? (h) => bind(item.subscription!.service, h) : undefined}
                  onTake={item.subscription ? take : undefined}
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
            </Section>
          ))}
        </div>
        <div className="stack">
          <WhereItLies config={config} />
          <History config={config} />
          {canAct && <AllAtOnce workload={workload} adapter={adapter} config={config} onImport={(s) => setPending((p) => ({ ...p, settings: { ...p.settings, ...s } }))} />}
        </div>
      </div>
      <ChangeBand count={pendingCount(pending)} changes={changes} job={shownJob} canApply={canAct && !under} busy={flow.busy}
        onApply={apply} onDiscard={discard} onClose={() => { setClosed(jobId); setMade(null); }} />
      <LeaveGuard id="config/leave" count={lost} stays={stays} summary={tn("{count} change is not applied yet.", "{count} changes are not applied yet.", lost)} />
      {flow.dialog}
    </div>
  );
}
