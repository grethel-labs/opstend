import { ONLINE_DEMO } from "./mode";
import { useContext, useEffect, useMemo, useState } from "react";
import { api, offline, setCsrf, type Session } from "./api";
import { Icon } from "./components/Icon";
import { Button, Choice, LeaveQuestion, Link, Text } from "./elements";
import { Frame } from "./frame/Frame";
import { Search } from "./frame/Search";
import { areas, currentArea, ownAreas } from "./look/nav";
import { pickLang } from "./languages";
import { Zorec } from "./components/Zorec";
import { RestartNotice } from "./components/RestartNotice";
import { WaitingChange } from "./components/jobFlow";
import type { FleetState } from "./components/mascot/status";
import { useSession, applyTheme, IslandContext, LangContext, loadCatalog, OverviewContext, type Catalog, type Island, SessionContext, storedTheme, useData, useRoute, useT, type Lang, type Theme } from "./lib";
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
import { Sheet, useLandOnSheet } from "./pages/Sheet";
import { Tour } from "./components/Tour";
import { Security } from "./pages/Security";
import { WorkloadDetail } from "./shop/WorkloadPage";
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
import { AskZorec } from "./elements/AskZorec";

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
  useLandOnSheet(session);
  const approving = /^#\/approve\/([A-Za-z0-9_.-]+)$/.exec(hash)?.[1];
  if (!session || !catalog) return null;
  document.documentElement.lang = lang;
  if (approving) {
    return <LangContext.Provider value={{ lang, catalog }}><ApproveLink token={approving} /></LangContext.Provider>;
  }
  return (
    <LangContext.Provider value={{ lang, catalog }}>
      <SessionContext.Provider value={{ session, refresh }}>
        {/* Inside the language of the reader, or its buttons stay English. */}
        <AskZorec />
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
  const [theme, setTheme] = useState<Theme>(storedTheme());
  const [asked, setAsked] = useState<{ text: string } | null>(null);
  const { data: ov, refresh: refreshOverview } = useData<Overview>("/api/overview");
  // Without a majority nothing is announced any more, so look again now and then.
  useEffect(() => {
    const timer = window.setInterval(refreshOverview, 15_000);
    return () => window.clearInterval(timer);
  }, [refreshOverview]);

  const [visit, setVisit] = useState(0);
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement).closest?.('a[href="#/infra/add"]');
      if (a) setVisit((v) => v + 1);
    };
    window.addEventListener("click", onClick);
    return () => window.removeEventListener("click", onClick);
  }, []);
  function cycleTheme() {
    const next: Theme = theme === "system" ? "dark" : theme === "dark" ? "light" : "system";
    applyTheme(next);
    setTheme(next);
  }

  const page = useMemo(() => {
    const p = route.path;
    if (p === "/") return <Operations />;
    if (p === "/sheet") return <Sheet />;
    if (p === "/infra") return <Infrastructure />;
    if (p === "/infra/add") return <AddHost key={`${visit}:${route.params.toString()}`} />;
    if (p === "/infra/clusters") return <ProxmoxClusters />;
    if (p.startsWith("/hosts/")) return <HostDetail key={p} id={decodeURIComponent(p.slice(7))} />;
    if (p.startsWith("/guests/")) return <GuestDetail key={p} id={decodeURIComponent(p.slice(8))} />;
    if (p.startsWith("/devices/")) return <DeviceDetail key={p} id={decodeURIComponent(p.slice(9))} />;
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
    <Frame all={areas(t, session.role === "admin")} path={route.path} waiting={ov?.decisions.length} top={<Search onAsk={(text) => setAsked({ text })} />} foot={
      <>
        <Button id="theme" name={t("Change theme")} effect="look" look="quiet" icon={theme === "dark" ? "moon" : "sun"} iconOnly onPress={cycleTheme} />
        <span>{t("Theme: {theme}", { theme: { system: t("System"), light: t("Light"), dark: t("Dark") }[theme] })}</span>
      </>
    }>
      <RestartNotice />
      <WaitingChange />
      {session.removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
      {island && <IslandBanner island={island} />}
      {!island && ov?.cluster?.quorum === false && (
        <div className="banner warn" role="alert">
          <Icon name="alert" />
          <span>{t("Too many controllers cannot be reached: nothing can be changed, and what you see may be out of date.")}</span>
          <Link id="recovery" name={t("What to do")} to="/settings?tab=recovery" look="plain" small />
        </div>
      )}
      {offline && <div className="banner warn">{t("Offline: you are seeing the last loaded state.")}</div>}
      {ONLINE_DEMO && (
        <Text id="app/online-demo" name={t("Online demo with example data.")} value={t("No server runs here and nothing really changes. Click around, preview jobs and approve them.")}>
          <div className="banner info" role="note" data-testid="online-demo">
            <span>
              <b>{t("Online demo with example data.")}</b> {t("No server runs here and nothing really changes. Click around, preview jobs and approve them.")}{" "}
              <Link id="documentation" name={t("Documentation")} href="../" />
            </span>
          </div>
        </Text>
      )}
      {page}
    </Frame>
    <Tour />
    <LeaveQuestion />
    <Zorec fleet={ov} asked={asked} />
    </OverviewContext.Provider>
    </IslandContext.Provider>
  );
}

/** A person who only makes API keys for the AI models: their keys and their account,
 * nothing of the fleet (the server refuses the rest too). */
function AiShell() {
  const t = useT();
  const { session, refresh } = useSession();
  const { lang } = useContext(LangContext);
  const { path } = useRoute();
  const mine = ownAreas(t);
  const open = currentArea(mine, path)?.id;
  return (
    <Frame all={mine} path={open ? path : "/"}>
      {open === "account" ? (
        <>
          <div className="page-head"><div><h1>{t("Account")}</h1><p className="muted">{session.name}</p></div></div>
          {session.source !== "oidc" && <><ChangePassword /><SignInSecurity /></>}
          <div className="row">
            <Choice id="account/language" name={t("Language")} field="language" effect="look" value={lang} options={LANGUAGES.map((l) => ({ value: l.code, name: l.name }))}
              onChange={(lang) => { void api.put<Session>("/api/session/lang", { lang }).then(refresh); }} />
            <Button id="account/sign-out" name={t("Sign out")} action="sign-out" call="DELETE /api/session" effect="change" look="quiet" onPress={async () => { await api.del("/api/session"); await refresh(); return { ok: true }; }} />
          </div>
        </>
      ) : open === "my-subscriptions" ? <SubscriptionsPage mine /> : <AiKeys />}
    </Frame>
  );
}
