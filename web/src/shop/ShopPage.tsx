import { useEffect, useMemo, useState } from "react";
import { api, type Job } from "../api";
import { MoveDialog } from "../components/MoveDialog";
import { RelocationOffers } from "../components/RelocationOffers";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Field, Link, Section, type ActionResult } from "../elements";
import { go, useCan, useData, useLang, useRoute, useT, useTn, when } from "../lib";
import { Flow } from "../look/drawings";
import { categories, counts, filterPrograms, sections, isInstalled, withUpdate } from "./filter";
import { useCategoryName } from "./categories";
import { useConfirm } from "./Confirm";
import { useNarrow } from "./useNarrow";
import { ProgramTile, type TileActions } from "./ProgramTile";
import { installPath, shopPath } from "./routes";
import { UpdateRuleForm } from "./UpdateRuleForm";
import { useRuleWords } from "./UpdateRule";
import { Waiting } from "./Waiting";
import type { Instance, Overview, Program, Segment, UpdateOptions, UpdateRule } from "./types";
import "./shop.css";

const SEGMENTS: readonly Segment[] = ["all", "waiting", "installed", "available", "updates", "sandboxes"];
const segmentOf = (value: string | null) => SEGMENTS.find((s) => s === value) ?? "all";

/** The applications page: what waits for a person on top, where applications come from and run as a
 * drawing, then the programs, and the fleet's update rule at the end. */
export function ShopPage() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const categoryName = useCategoryName();
  const words = useRuleWords();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const flow = useJobFlow();
  const confirm = useConfirm("shop-confirm");
  const { data, error, reload } = useData<Overview>("/api/apps/overview", ["job", "workload", "adapter_build"]);
  const { data: fleet, reload: reloadFleet } = useData<{ policy: UpdateRule; options: UpdateOptions }>("/api/apps/update-default", []);
  const [q, setQ] = useState("");
  const { params } = useRoute();
  const start = params.get("filter");
  const [seg, setSeg] = useState<Segment>(segmentOf(start));
  useEffect(() => setSeg(segmentOf(start)), [start]);
  const [cat, setCat] = useState("all");
  const [looking, setLooking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [moving, setMoving] = useState<Instance | null>(null);
  const narrow = useNarrow();
  const [opened, setOpened] = useState(false);

  const programs = data?.programs ?? [];
  const shown = useMemo(() => filterPrograms(programs, { q, seg, cat }), [programs, q, seg, cat]);
  const parts = sections(shown);
  const n = useMemo(() => counts(programs, { q, cat }), [programs, q, cat]);
  const cats = useMemo(() => categories(programs), [programs]);
  if (!data) return error ? <div className="banner bad" data-testid="shop-error" role="alert">{error} <Button id="shop-retry" name={t("Try again")} small effect="look" onPress={reload} /></div> : <Loading />;

  const segments: Record<Segment, string> = {
    all: t("All"), waiting: t("Waits for you"), installed: t("Installed"), available: t("Not installed"), updates: t("Updates"), sandboxes: t("Sandboxes"),
  };
  const fail = (e: unknown): ActionResult => {
    const reason = String((e as Error).message);
    setProblem(reason);
    return { ok: false, reason };
  };
  const post = async (call: () => Promise<unknown>): Promise<ActionResult> => {
    setProblem(null);
    try { await call(); reload(); return { ok: true }; } catch (e) { return fail(e); }
  };

  const actions: TileActions = {
    promote: (workload) => flow.start(() => api.post<Job>(`/api/workloads/${workload}/actions`, { action: "promote" })),
    remove: (i) => flow.start(() => api.post<Job>(`/api/workloads/${i.workload}/actions`, { action: "remove", purge: i.environment === "sandbox" })),
    move: async (i) => { setMoving(i); return { ok: true, waits: "confirmation" }; },
    discard: (workload, name) => confirm.ask({
      title: t("Discard {name}?", { name }), say: t("What was planned is removed. Nothing runs that could be lost."), yes: t("Discard"), danger: true,
      run: async () => { await api.post(`/api/workloads/${encodeURIComponent(workload)}/discard`); reload(); },
    }),
    take: async (p: Program) => {
      if (!p.found) return { ok: false, reason: t("That did not work") };
      setProblem(null);
      try {
        const r = await api.post<{ saved: string }>("/api/catalog/published/take", { key: p.found.key });
        go(installPath(r.saved));
        return { ok: true };
      } catch (e) { return fail(e); }
    },
  };

  async function lookNow() {
    setLooking(true);
    try { return await post(() => api.post("/api/catalog/published/look")); } finally { setLooking(false); }
  }

  const status = data.checked_at
    ? (data.next_check_at && data.interval_hours !== null
      ? t("Catalog and updates are fetched automatically. Last checked {when} in {sources}, next check at {time}.", {
        when: when(data.checked_at, lang), sources: tn("{count} source", "{count} sources", data.sources),
        time: new Date(data.next_check_at).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" }),
      })
      : t("Last checked {when} in {sources}. Checks run when you ask.", { when: when(data.checked_at, lang), sources: tn("{count} source", "{count} sources", data.sources) }))
    : t("Nothing has been looked at yet.");

  const installed = programs.filter(isInstalled);
  const rule = words[fleet?.policy ?? data.update_default];
  const hosts = new Set(installed.flatMap((p) => p.instances.map((i) => i.host_name).filter(Boolean))).size;
  const sourceCount = tn("{count} source", "{count} sources", data.sources);
  const programCount = tn("{count} program", "{count} programs", programs.length);
  const installedCount = t("Installed: {count}", { count: installed.length });
  const sentence = t("Applications come from {sources}; {installed} of {programs}. Updates: {rule}.", { sources: sourceCount, installed: installedCount, programs: programCount, rule });
  const askToLook = () => confirm.ask({ title: t("Look now?"), say: t("OpsTend asks the sources for new versions. Nothing is installed."), yes: t("Look now"), run: lookNow });

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Applications")}</h1>
          <p className="muted">{t("Everything in one place: what runs, what is new and what you can install.")}</p>
        </div>
        {canAct && <div className="row"><Link id="shop-own" name={t("Add your own software")} to="/apps/new" icon="link" look="plain" /></div>}
      </div>

      {[...data.problems.map((x) => x.text), ...(problem ? [problem] : [])].map((x) => <div key={x} className="banner warn small">{x}</div>)}
      <Waiting programs={programs} />
      <RelocationOffers />

      <Section id="shop-flow" name={t("Where applications come from and where they run")} title={null} data-testid="shop-flow" data-shop="flow">
        {/* a phone folds the drawing into its one sentence; a wide screen keeps it open */}
        <details className="shop-way" open={!narrow || opened} onToggle={(e) => narrow && setOpened(e.currentTarget.open)}>
        <summary>{sentence}</summary>
        <Flow label={sentence}
          stages={[
            { things: [{ key: "sources", name: sourceCount, to: { id: "shop-flow/sources", path: shopPath("/sources") }, note: data.checked_at ? t("Looked {time}", { time: when(data.checked_at, lang) }) : t("Not looked yet.") }] },
            { by: t("new versions"), things: [{ key: "catalog", name: programCount, note: t("Updates: {count}", { count: programs.filter(withUpdate).length }) }] },
            { by: rule, things: [{ key: "running", name: installedCount, to: { id: "shop-flow/installed", path: shopPath("?filter=installed") }, note: tn("on {count} host", "on {count} hosts", hosts) }] },
          ]} />
        <div className="shop-status small" data-testid="shop-status">
          <span>{status}</span>
          {canAct && <Button id="shop-status/look" name={looking || data.looking ? t("Looking …") : t("Look now")} small effect="change" disabled={data.looking ? t("Looking …") : false} busy={looking} onPress={askToLook} />}
          <Link id="shop-status/sources" name={t("Manage sources")} to={shopPath("/sources")} small look="quiet" />
          <Link id="shop-status/system" name={t("System services")} to={shopPath("/system")} small look="quiet" />
        </div>
        </details>
      </Section>

      <div className="shop-bar">
        <Field id="shop-search" name={t("Search applications")} labelHidden type="search" value={q} onChange={setQ} placeholder={t("Search applications")} />
        <Choice id="shop-filter" name={t("Show")} labelHidden look="chips" effect="look" value={seg} onChange={(value) => setSeg(value as Segment)}
          options={SEGMENTS.map((value) => ({ value, name: `${segments[value]} ${n[value]}` }))} />
      </div>
      {cats.length > 1 && (
        <Choice id="shop-category" name={t("Categories")} labelHidden look="menu" effect="look" value={cat} onChange={setCat}
          options={[{ value: "all", name: t("All categories") }, ...cats.map((c) => ({ value: c.name, name: categoryName(c.name) }))]} />
      )}

      {shown.length === 0 && (
        <div className="empty" data-testid="shop-empty"><b>{t("Nothing found")}</b><p>{t("No program fits the search and filter. You can add any software yourself.")}</p><Link id="shop-empty/add" name={t("Add any software")} to="/apps/new" look="plain" /></div>
      )}
      {parts.installed.length > 0 && (
        <section data-testid="section-installed" data-shop="part" aria-labelledby="sec-installed">
          <h2 id="sec-installed">{t("Installed")} <span className="muted">{parts.installed.length}</span></h2>
          <p className="muted small">{t("Runs at your place, system services and sandboxes included")}</p>
          <div className="app-grid">{parts.installed.map((p) => <ProgramTile key={p.id} program={p} canAct={canAct} actions={actions} />)}</div>
        </section>
      )}
      {(parts.available.length > 0 || shown.length > 0) && (
        <section data-testid="section-available" data-shop="part" aria-labelledby="sec-available">
          <h2 id="sec-available">{t("Not installed yet")} <span className="muted">{parts.available.length}</span></h2>
          <p className="muted small">{t("One tile per program; you choose the variant while installing")}</p>
          <div className="app-grid">
            {parts.available.map((p) => <ProgramTile key={p.id} program={p} canAct={canAct} actions={actions} />)}
            {canAct && (
              <Section id="shop-add" name={t("Not there?")}>
                <p className="muted">{t("Give a repository or an installation guide. A model writes the adapter, OpsTend tries it in a sandbox, you approve.")}</p>
                <Link id="shop-add/go" name={t("Add any software")} to="/apps/new" look="plain" />
              </Section>
            )}
          </div>
        </section>
      )}

      <Section id="update-default" name={t("Automatic updates")} data-testid="update-default">
        {isAdmin && fleet
          ? <UpdateRuleForm id="update-default" rule={fleet.policy} options={fleet.options}
              onSave={async (policy, options) => { await api.put("/api/apps/update-default", { policy, options }); reloadFleet(); reload(); }} />
          : <span>{rule}</span>}
      </Section>
      {moving && <MoveDialog workload={moving.workload} name={moving.name} from={moving.host_name ?? ""} open onClose={() => setMoving(null)} onStart={flow.start} />}
      {confirm.dialog}
      {flow.dialog}
    </>
  );
}
