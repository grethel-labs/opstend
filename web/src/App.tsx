import { asset, ONLINE_DEMO } from "./mode";
import { useEffect, useMemo, useState } from "react";
import { api, offline, onLive, setCsrf, type Device, type Guest, type Host, type Session } from "./api";
import { Icon } from "./components/Icon";
import { pickLang } from "./languages";
import { Zorec } from "./components/Zorec";
import { RestartNotice } from "./components/RestartNotice";
import type { FleetState } from "./components/mascot/status";
import { useSession, applyTheme, go, href, IslandContext, LangContext, loadCatalog, OverviewContext, type Catalog, type Island, SessionContext, storedTheme, useData, useRoute, useT, type Lang, type Theme } from "./lib";
import { IslandBanner, IslandPage } from "./pages/Island";
import { Cluster } from "./pages/Cluster";
import { DeviceDetail, GuestDetail, HostDetail, ObjectRedirect } from "./pages/Details";
import { Infrastructure } from "./pages/Infrastructure";
import { JobDetail, Jobs } from "./pages/Jobs";
import { Login } from "./pages/Login";
import { ApproveLink } from "./pages/ApproveLink";
import { Managed } from "./pages/Managed";
import { Setup } from "./pages/Setup";
import { Network } from "./pages/Network";
import { Operations } from "./pages/Operations";
import { Security } from "./pages/Security";
import { WorkloadDetail } from "./pages/Apps";
import { ShopPage } from "./shop/ShopPage";
import { oldTabTarget } from "./shop/routes";
import { Redirect } from "./shop/Redirect";
import { ReviewPage } from "./shop/ReviewPage";
import { ShopInstall } from "./shop/ShopInstall";
import { ProgramPage } from "./shop/ProgramPage";
import { AddPage, SourcesPage, SystemPage } from "./shop/ShopSidePages";
import { AddSoftware, BuildDetail } from "./pages/AddSoftware";
import { WriteAdapter } from "./pages/WriteAdapter";
import { Settings } from "./pages/Settings";
import { Console } from "./pages/Console";
import { AddHost } from "./pages/AddHost";
import { ProxmoxClusters } from "./pages/ProxmoxClusters";
import { Screen } from "./pages/Screen";
import { Updates } from "./pages/Updates";
import { AiKeys } from "./pages/AiKeys";
import { SubscriptionsPage } from "./subscriptions/SubscriptionsPage";
import { ChangePassword, SignInSecurity } from "./pages/SignInSecurity";
import { LANGUAGES } from "./languages";

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const hash = useRoute() && window.location.hash; // a link from a notification needs no session
  const refresh = () =>
    api.get<Session>("/api/session").then((s) => {
      setCsrf(s.csrf);
      setSession(s);
    });
  useEffect(() => {
    refresh();
    applyTheme(storedTheme());
  }, []);
  const lang: Lang = session?.lang ?? pickLang(navigator.language);
  useEffect(() => {
    if (session) loadCatalog(lang).then(setCatalog);
  }, [session, lang]);
  const approving = /^#\/approve\/([A-Za-z0-9_.-]+)$/.exec(hash)?.[1];
  if (!session || !catalog) return null;
  document.documentElement.lang = lang;
  if (approving) {
    return <LangContext.Provider value={{ lang, catalog }}><ApproveLink token={approving} /></LangContext.Provider>;
  }
  return (
    <LangContext.Provider value={{ lang, catalog }}>
      <SessionContext.Provider value={{ session, refresh }}>
        {session.managed_by ? <Managed session={session} /> : session.user ? (session.role === "ai" ? <AiShell /> : <Shell />) : session.setup || session.joining ? <Setup session={session} onDone={refresh} /> : <Login onDone={refresh} removed={session.removed} oidc={session.oidc ?? null} island={session.island ?? null} />}
      </SessionContext.Provider>
    </LangContext.Provider>
  );
}

type Overview = FleetState & { cluster?: { quorum?: boolean; island?: Island | null } };

function Shell() {
  const t = useT();
  const { session } = useSession();
  const route = useRoute();
  const [menu, setMenu] = useState(false);
  const [theme, setTheme] = useState<Theme>(storedTheme());
  const { data: ov, refresh: refreshOverview } = useData<Overview>("/api/overview");
  // Without a majority nothing is announced any more, so look again now and then.
  useEffect(() => {
    const timer = window.setInterval(refreshOverview, 15_000);
    return () => window.clearInterval(timer);
  }, [refreshOverview]);
  const [live, setLive] = useState(true);

  useEffect(() => setMenu(false), [route.path]);
  const [visit, setVisit] = useState(0);
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement).closest?.('a[href="#/infra/add"]');
      if (a) setVisit((v) => v + 1);
    };
    window.addEventListener("click", onClick);
    return () => window.removeEventListener("click", onClick);
  }, []);
  useEffect(() => onLive(() => setLive(true)), []);

  const section = "/" + (route.path.split("/")[1] ?? "");
  const decisions = ov?.decisions.length ?? 0;
  const nav: { group?: string; path: string; icon: string; label: string; badge?: number }[] = [
    { path: "/", icon: "ops", label: t("Operations"), badge: decisions },
    { group: t("Infrastructure"), path: "/infra", icon: "server", label: t("Systems") },
    { path: "/apps", icon: "box", label: t("Applications") },
    { path: "/network", icon: "network", label: t("Network") },
    { group: t("Care"), path: "/security", icon: "shield", label: t("Security") },
    { path: "/updates", icon: "refresh", label: t("Updates") },
    ...(session.role === "admin" ? [{ path: "/subscriptions", icon: "card", label: t("Subscriptions") }] : []),
    { path: "/jobs", icon: "list", label: t("Jobs and log") },
    { group: "OpsTend", path: "/cluster", icon: "cluster", label: t("Cluster and roles") },
    { path: "/settings", icon: "settings", label: t("Settings") },
    { path: "/keys", icon: "link", label: t("My API keys") },
    { path: "/subscriptions/mine", icon: "card", label: t("My subscriptions") },
  ];

  function cycleTheme() {
    const next: Theme = theme === "system" ? "dark" : theme === "dark" ? "light" : "system";
    applyTheme(next);
    setTheme(next);
  }

  const page = useMemo(() => {
    const p = route.path;
    if (p === "/") return <Operations />;
    if (p === "/infra") return <Infrastructure />;
    if (p === "/infra/add") return <AddHost key={`${visit}:${route.params.toString()}`} />;
    if (p === "/infra/clusters") return <ProxmoxClusters />;
    if (p.startsWith("/hosts/")) return <HostDetail id={decodeURIComponent(p.slice(7))} />;
    if (p.startsWith("/guests/")) return <GuestDetail id={decodeURIComponent(p.slice(8))} />;
    if (p.startsWith("/devices/")) return <DeviceDetail id={decodeURIComponent(p.slice(9))} />;
    if (p.startsWith("/object/")) return <ObjectRedirect id={decodeURIComponent(p.slice(8))} />;
    if (p === "/apps/new" || p === "/services/new") return <AddSoftware key={route.params.get("repo") ?? ""} />;
    if (p === "/apps/write") return <WriteAdapter />;
    const reviewRoute = /^\/apps\/([^/]+)\/updates\/([^/]+)$/.exec(p);
    if (reviewRoute) return <ReviewPage key={p} workload={decodeURIComponent(reviewRoute[1])} review={decodeURIComponent(reviewRoute[2])} />;
    if (p.startsWith("/apps/builds/")) return <BuildDetail id={decodeURIComponent(p.slice(13))} />;
    if (p === "/apps" || p === "/services") {
      const moved = oldTabTarget(route.params.get("tab"));
      return moved ? <Redirect to={moved} /> : <ShopPage key={route.params.toString()} />;
    }
    // The hidden prefix the shop had while it was built (releases 1.86 to 1.89).
    if (p === "/apps/shop" || p.startsWith("/apps/shop/")) return <Redirect to={`/apps${p.slice("/apps/shop".length)}`} />;
    if (p === "/apps/sources") return <SourcesPage />;
    if (p === "/apps/system") return <SystemPage />;
    if (p === "/apps/add") return <AddPage compare={route.params.get("tab") === "compare"} />;
    if (p.startsWith("/apps/install/")) return <ShopInstall key={p} id={decodeURIComponent(p.slice("/apps/install/".length))} />;
    if (p.startsWith("/apps/program/")) return <ProgramPage key={p} id={decodeURIComponent(p.slice("/apps/program/".length))} />;
    if (p.startsWith("/apps/")) return <WorkloadDetail key={p} id={decodeURIComponent(p.slice(6))} />;
    if (p.startsWith("/network")) return <Network />;
    if (p === "/security") return <Security />;
    if (p === "/updates") return <Updates />;
    if (p.startsWith("/jobs/")) return <JobDetail id={decodeURIComponent(p.slice(6))} />;
    if (p === "/jobs") return <Jobs />;
    if (p === "/cluster") return <Cluster />;
    if (p === "/island") return <IslandPage />;
    if (p === "/console") return <Console />;
    if (p === "/screen") return <Screen />;
    if (p === "/keys") return <AiKeys />;
    if (p === "/subscriptions") return <SubscriptionsPage key="all" mine={false} />;
    if (p === "/subscriptions/mine") return <SubscriptionsPage key="mine" mine />;
    if (p === "/settings") return <Settings theme={theme} setTheme={(x) => { applyTheme(x); setTheme(x); }} />;
    return <Operations />;
  }, [route.path, route.params.toString(), theme, visit]);

  // The overview is looked at again every 15 seconds; until it arrives, the session says.
  const island = ov ? ov.cluster?.island ?? null : session.island ?? null;
  return (
    <IslandContext.Provider value={island}>
    <OverviewContext.Provider value={ov}>
    <div className="shell">
      <nav className={`nav${menu ? " open" : ""}`} aria-label={t("Main navigation")}>
        <a className="brand" href={href("/")}>
          <img src={asset("brand/opstend-dark.svg")} alt="" />
          <span><b>OpsTend</b><small>by Grethel Labs</small></span>
        </a>
        {nav.map((n) => (
          <div key={n.path} style={{ display: "contents" }}>
            {n.group && <h4>{n.group}</h4>}
            <a href={href(n.path)} aria-current={(route.path.startsWith("/subscriptions") ? route.path === n.path : section === n.path) || (n.path === "/infra" && ["/hosts", "/guests", "/devices"].includes(section)) ? "page" : undefined}>
              <Icon name={n.icon} />{n.label}
              {n.badge ? <span className="badge">{n.badge}</span> : null}
            </a>
          </div>
        ))}
        <div className="foot">OpsTend · {t("Live")}{live ? " ●" : ""}</div>
      </nav>
      <div className="main">
        <header className="top">
          <button className="icon-btn menu-btn" onClick={() => setMenu((m) => !m)} aria-label={t("Menu")}>
            <Icon name="menu" />
          </button>
          <Search />
          <div className="spacer" />
          <button className="icon-btn" onClick={cycleTheme} title={t("Theme: {theme}", { theme })} aria-label={t("Change theme")}>
            <Icon name={theme === "dark" ? "moon" : "sun"} />
          </button>
        </header>
        <main className="content" id="main">
          <RestartNotice />
          {session.removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
          {island && <IslandBanner island={island} />}
          {!island && ov?.cluster?.quorum === false && (
            <div className="banner warn" role="alert">
              <Icon name="alert" />
              <span>{t("Too many controllers cannot be reached: nothing can be changed, and what you see may be out of date.")}</span>
              <a className="btn small" href={href("/settings?tab=recovery")}>{t("What to do")}</a>
            </div>
          )}
          {offline && <div className="banner warn">{t("Offline: you are seeing the last loaded state.")}</div>}
          {ONLINE_DEMO && (
            <div className="banner info" role="note" data-zorec="online-demo">
              <span>
                <b>{t("Online demo with example data.")}</b> {t("No server runs here and nothing really changes. Click around, preview jobs and approve them.")}{" "}
                <a href="../" rel="noreferrer">{t("Documentation")}</a>
              </span>
            </div>
          )}
          {page}
        </main>
      </div>
      <nav className="tabbar" aria-label={t("Quick navigation")}>
        {[
          { path: "/", icon: "ops", label: t("Ops") },
          { path: "/infra", icon: "server", label: t("Systems") },
          { path: "/network", icon: "network", label: t("Network") },
          { path: "/jobs", icon: "list", label: t("Jobs") },
        ].map((n) => (
          <a key={n.path} href={href(n.path)} aria-current={section === n.path ? "page" : undefined}><Icon name={n.icon} size={22} />{n.label}</a>
        ))}
        <a href="#" onClick={(e) => { e.preventDefault(); setMenu(true); }}><Icon name="menu" size={22} />{t("More")}</a>
      </nav>
      <Zorec fleet={ov} />
    </div>
    </OverviewContext.Provider>
    </IslandContext.Provider>
  );
}

function Search() {
  const t = useT();
  const [q, setQ] = useState("");
  const { data: hosts } = useData<Host[]>(q ? "/api/hosts" : null, []);
  const { data: guests } = useData<Guest[]>(q ? "/api/guests" : null, []);
  const { data: net } = useData<{ devices: Device[] }>(q ? "/api/network" : null, []);
  const needle = q.toLowerCase();
  const hits = !q ? [] : [
    ...(hosts ?? []).filter((h) => `${h.name} ${h.address}`.toLowerCase().includes(needle)).map((h) => ({ kind: "Host", name: h.name, to: `/hosts/${encodeURIComponent(h.id)}` })),
    ...(guests ?? []).filter((g) => `${g.name} ${g.native_id} ${g.nics.flatMap((n) => n.ips).join(" ")}`.toLowerCase().includes(needle)).map((g) => ({ kind: g.kind.toUpperCase(), name: g.name, to: `/guests/${encodeURIComponent(g.id)}` })),
    ...(net?.devices ?? []).filter((d) => `${d.name} ${d.model} ${d.address}`.toLowerCase().includes(needle)).map((d) => ({ kind: d.model, name: d.name, to: `/devices/${encodeURIComponent(d.id)}` })),
  ].slice(0, 10);
  return (
    <div className="search">
      <Icon name="search" size={16} />
      <label className="sr-only" htmlFor="global-search">{t("Search")}</label>
      <input id="global-search" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === "Escape") setQ(""); if (e.key === "Enter" && hits[0]) { go(hits[0].to); setQ(""); } }}
        placeholder={t("Search host, VM, container, device or address")} autoComplete="off" />
      {hits.length > 0 && (
        <div className="search-results" role="listbox">
          {hits.map((h) => (
            <a key={h.to} href={href(h.to)} onClick={() => setQ("")}><b>{h.name}</b><span className="muted">{h.kind}</span></a>
          ))}
        </div>
      )}
    </div>
  );
}

/** A person who only makes API keys for the AI models: their keys and their account,
 * nothing of the fleet (the server refuses the rest too). */
function AiShell() {
  const t = useT();
  const { session, refresh } = useSession();
  const route = useRoute();
  const [menu, setMenu] = useState(false);
  const account = route.path === "/account";
  const subscriptions = route.path === "/subscriptions/mine";
  const nav = [
    { path: "/", icon: "link", label: t("My API keys") },
    { path: "/subscriptions/mine", icon: "card", label: t("My subscriptions") },
    { path: "/account", icon: "settings", label: t("Account") },
  ];
  return (
    <div className="shell">
      <nav className={`nav${menu ? " open" : ""}`} aria-label={t("Main navigation")}>
        <a className="brand" href={href("/")}>
          <img src={asset("brand/opstend-dark.svg")} alt="" />
          <span><b>OpsTend</b><small>by Grethel Labs</small></span>
        </a>
        {nav.map((n) => (
          <a key={n.path} href={href(n.path)} aria-current={n.path === (account ? "/account" : subscriptions ? "/subscriptions/mine" : "/") ? "page" : undefined}><Icon name={n.icon} />{n.label}</a>
        ))}
      </nav>
      <div className="main">
        <header className="top">
          <button className="icon-btn menu-btn" onClick={() => setMenu((m) => !m)} aria-label={t("Menu")}><Icon name="menu" /></button>
          <div className="spacer" />
        </header>
        <main className="content" id="main">
          {account ? (
            <>
              <div className="page-head"><div><h1>{t("Account")}</h1><p className="muted">{session.name}</p></div></div>
              {session.source !== "oidc" && <><ChangePassword /><SignInSecurity /></>}
              <div className="row">
                <label className="row small">
                  <span className="muted">{t("Language")}</span>
                  <select className="field" name="language" value={session.lang} onChange={(e) => api.put<Session>("/api/session/lang", { lang: e.target.value }).then(refresh)}>
                    {LANGUAGES.map((l) => <option key={l.code} value={l.code} lang={l.code}>{l.name}</option>)}
                  </select>
                </label>
                <button className="btn ghost" onClick={() => api.del("/api/session").then(refresh)}>{t("Sign out")}</button>
              </div>
            </>
          ) : subscriptions ? <SubscriptionsPage mine /> : <AiKeys />}
        </main>
      </div>
    </div>
  );
}
