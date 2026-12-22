import { useMemo, useState } from "react";
import { api, type Job } from "../api";
import { Icon } from "../components/Icon";
import { RelocationOffers } from "../components/RelocationOffers";
import { Loading, useJobFlow } from "../components/ui";
import { go, href, useCan, useData, useLang, useRoute, useT, useTn, when } from "../lib";
import { categories, counts, filterPrograms, sections } from "./filter";
import { useCategoryName } from "./categories";
import { ProgramTile } from "./ProgramTile";
import { installPath, shopPath } from "./routes";
import { UpdateRuleChoice } from "./UpdateRule";
import type { Overview, Program, Segment, UpdateOptions, UpdateRule } from "./types";

/** The applications page (layout A): two sections built only from the server's overview. */
export function ShopPage() {
  const t = useT();
  const categoryName = useCategoryName();
  const tn = useTn();
  const lang = useLang();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, error, reload } = useData<Overview>("/api/apps/overview", ["job", "workload", "adapter_build"]);
  const [q, setQ] = useState("");
  const { params } = useRoute();
  const start = params.get("filter");
  const [seg, setSeg] = useState<Segment>(["installed", "available", "updates", "sandboxes"].includes(start ?? "") ? (start as Segment) : "all");
  const [cat, setCat] = useState("all");
  const [looking, setLooking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const isAdmin = useCan("admin");
  const { data: fleet, reload: reloadFleet } = useData<{ policy: UpdateRule; options: UpdateOptions }>("/api/apps/update-default", []);

  const programs = data?.programs ?? [];
  const shown = useMemo(() => filterPrograms(programs, { q, seg, cat }), [programs, q, seg, cat]);
  const parts = sections(shown);
  const n = useMemo(() => counts(programs, { q, cat }), [programs, q, cat]);
  const cats = useMemo(() => categories(programs), [programs]);
  if (!data) return error ? <div className="banner bad" data-testid="shop-error" role="alert">{error} <button className="btn small" onClick={reload}>{t("Try again")}</button></div> : <Loading />;

  const segments: { id: Segment; label: string }[] = [
    { id: "all", label: t("All") },
    { id: "installed", label: t("Installed") },
    { id: "available", label: t("Not installed") },
    { id: "updates", label: t("Updates") },
    { id: "sandboxes", label: t("Sandboxes") },
  ];
  const rules: Record<UpdateRule, string> = {
    autonomous: t("Fully automatic with Zorec"), automatic: t("Fixes automatically, ask for the rest"), ask: t("Always ask"), off: t("Off"),
  };

  async function lookNow() {
    setLooking(true);
    setProblem(null);
    try { await api.post("/api/catalog/published/look"); reload(); } catch (e) { setProblem(String((e as Error).message)); } finally { setLooking(false); }
  }
  async function saveFleet(policy: UpdateRule, options: UpdateOptions) {
    setProblem(null);
    try { await api.put("/api/apps/update-default", { policy, options }); reloadFleet(); reload(); } catch (e) { setProblem(String((e as Error).message)); }
  }
  const promote = (workload: string) => flow.start(() => api.post<Job>(`/api/workloads/${workload}/actions`, { action: "promote" }));
  async function discard(workload: string) {
    setProblem(null);
    try { await api.post(`/api/workloads/${encodeURIComponent(workload)}/discard`); reload(); } catch (e) { setProblem(String((e as Error).message)); }
  }
  async function take(p: Program) {
    if (!p.found) return;
    setProblem(null);
    try {
      const r = await api.post<{ saved: string }>("/api/catalog/published/take", { key: p.found.key });
      go(installPath(r.saved));
    } catch (e) { setProblem(String((e as Error).message)); }
  }

  const status = data.checked_at
    ? (data.next_check_at && data.interval_hours !== null
      ? t("Catalog and updates are fetched automatically. Last checked {when} in {sources}, next check at {time}.", {
        when: when(data.checked_at, lang), sources: tn("{count} source", "{count} sources", data.sources),
        time: new Date(data.next_check_at).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" }),
      })
      : t("Last checked {when} in {sources}. Checks run when you ask.", { when: when(data.checked_at, lang), sources: tn("{count} source", "{count} sources", data.sources) }))
    : t("Nothing has been looked at yet.");

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Applications")}</h1>
          <p className="muted">{t("Everything in one place: what runs, what is new and what you can install.")}</p>
        </div>
        {canAct && <div className="row"><a className="btn" href={href("/apps/new")}><Icon name="link" />{t("Add your own software")}</a></div>}
      </div>

      <div className="shop-bar" data-zorec="apps-search">
        <input className="field" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("Search applications")} aria-label={t("Search applications")} />
        <div className="seg" role="group" aria-label={t("Show")}>
          {segments.map((s) => (
            <button key={s.id} aria-pressed={seg === s.id} data-testid={`filter-${s.id}`} onClick={() => setSeg(s.id)}>{s.label} <span className="muted">{n[s.id]}</span></button>
          ))}
        </div>
        <a className="chip role-system" href={href(shopPath("/system"))}>{t("System services")}</a>
      </div>
      {cats.length > 1 && (
        <div className="chips" role="group" aria-label={t("Categories")}>
          <button aria-pressed={cat === "all"} onClick={() => setCat("all")}>{t("All categories")}</button>
          {cats.map((c) => <button key={c.name} aria-pressed={cat === c.name} onClick={() => setCat(c.name)}>{categoryName(c.name)}</button>)}
        </div>
      )}

      <div className="shop-status small" data-testid="shop-status">
        <span>{status}</span>
        {canAct && <button className="btn small" disabled={looking || data.looking} onClick={lookNow}>{looking || data.looking ? t("Looking …") : t("Look now")}</button>}
        <a className="btn small" href={href(shopPath("/sources"))}>{t("Manage sources")}</a>
      </div>
      {[...data.problems.map((x) => x.text), ...(problem ? [problem] : [])].map((x) => <div key={x} className="banner warn small">{x}</div>)}
      <div className="shop-rule small" data-testid="update-default">
        <b>{t("Automatic updates")}</b>
        {isAdmin && fleet
          ? <UpdateRuleChoice rule={fleet.policy} options={fleet.options} onChange={(policy, options) => void saveFleet(policy, options)} />
          : <span>{rules[fleet?.policy ?? data.update_default]}</span>}
      </div>
      <RelocationOffers />
      {flow.dialog}

      {shown.length === 0 && (
        <div className="empty" data-testid="shop-empty"><b>{t("Nothing found")}</b><p>{t("No program fits the search and filter. You can add any software yourself.")}</p><a className="btn" href={href("/apps/new")}>{t("Add any software")}</a></div>
      )}
      {parts.installed.length > 0 && (
        <section data-testid="section-installed" aria-labelledby="sec-installed">
          <h2 id="sec-installed">{t("Installed")} <span className="muted">{parts.installed.length}</span></h2>
          <p className="muted small">{t("Runs at your place, system services and sandboxes included")}</p>
          <div className="app-grid">{parts.installed.map((p) => <ProgramTile key={p.id} program={p} canAct={canAct} onPromote={promote} onDiscard={discard} />)}</div>
        </section>
      )}
      {(parts.available.length > 0 || shown.length > 0) && (
        <section data-testid="section-available" aria-labelledby="sec-available">
          <h2 id="sec-available">{t("Not installed yet")} <span className="muted">{parts.available.length}</span></h2>
          <p className="muted small">{t("One tile per program; you choose the variant while installing")}</p>
          <div className="app-grid">
            {parts.available.map((p) => <ProgramTile key={p.id} program={p} canAct={canAct} onTake={take} />)}
            {canAct && (
              <article className="card app-card add-tile">
                <b>{t("Not there?")}</b>
                <p>{t("Give a repository or an installation guide. A model writes the adapter, OpsTend tries it in a sandbox, you approve.")}</p>
                <a className="btn" href={href("/apps/new")}>{t("Add any software")}</a>
              </article>
            )}
          </div>
        </section>
      )}
    </>
  );
}
