import { useState } from "react";
import { BigFact, Choice, Link, List, Section, State, Waits } from "../elements";
import { useT, useTn } from "../lib";
import "./overview.css";
import { initials, ordered, useAppsSecrets, type AppSecrets } from "./apps";

/** Settings → Secrets, section Applications: what each application holds in OpenBao, what needs a person. */
export function AppsOverview() {
  const t = useT();
  const tn = useTn();
  const state = useAppsSecrets();
  const [only, setOnly] = useState(false);
  if (state.status === "absent" || state.status === "loading") return <Waits on={state.status === "loading"} />;
  const title = t("Applications");
  const sub = t("What each application holds in OpenBao and whether something is missing. Names only, never values.");
  if (!state.data) {
    return <Section id="secrets/applications" name={title} sub={sub}><div data-testid="secrets-applications"><div className="banner warn" role="alert">{state.error}</div></div></Section>;
  }
  const apps = state.data.applications;
  const needing = apps.filter((a) => a.state === "needs_you");
  const sum = (key: "secrets" | "subscriptions") => apps.reduce((n, a) => n + a[key], 0);
  // A row without a path keeps its secrets outside OpenBao (OpenBao's own access data); not counted as in OpenBao.
  const inOpenbao = apps.reduce((n, a) => n + (a.path ? a.secrets : 0), 0);
  const shown = ordered(only ? needing : apps);
  const pill = (a: AppSecrets) => a.state === "complete" ? <State tone="ok">{t("Complete")}</State>
    : a.state === "waits" ? <State tone="info">{t("Waits for OpenBao")}</State>
      : <State tone="warn">{tn("{count} thing needs you", "{count} things need you", a.needs.length)}</State>;
  const tab = (a: AppSecrets) => `/apps/${encodeURIComponent(a.id)}?tab=config`;
  const needs = needing.flatMap((a) => a.needs.map((n) => ({ app: a, need: n })));
  const tile = (key: string, name: string, value: number) => (
    <BigFact id={`secrets/applications/${key}`} name={name} value={String(value)} data-testid={`tile-${key}`} state={key === "needs" && value ? "warning" : undefined} />
  );
  return (
    <Section id="secrets/applications" name={title} sub={sub}>
      <div className="stack apps-secrets" data-testid="secrets-applications">
        {state.error && <div className="banner warn small" role="alert">{state.error}</div>}
        {apps.length === 0 ? <div className="empty">{t("No application keeps values here yet.")}</div> : <>
          <div className="apps-tiles">
            {tile("applications", t("applications"), apps.length)}
            {tile("secrets", t("secrets in OpenBao"), inOpenbao)}
            {tile("subscriptions", t("subscription credentials in use"), sum("subscriptions"))}
            {tile("needs", t("need you"), needing.length)}
          </div>
          {needing.length > 0 && (
            <div className="apps-needs-note">
              <h3>{t("Needs you")}</h3>
              <List id="secrets/applications/needs" name={t("Needs you")} data-testid="apps-needs" items={needs} idOf={(x) => `${x.app.id}:${x.need.name}`} nameOf={(x) => `${x.app.name}: ${x.need.text}`}>
                {({ app, need }) => <><span><b>{app.name}</b>: {need.text}</span><Link id={`secrets/applications/needs/${app.id}:${need.name}/open`} name={t("Open")} to={tab(app)} /></>}
              </List>
            </div>
          )}
          <Choice id="secrets/applications/show" name={t("Show")} look="chips" effect="look" labelHidden value={only ? "needs" : "all"} onChange={(v) => setOnly(v === "needs")}
            options={[{ value: "all", name: `${t("All")} · ${apps.length}` }, { value: "needs", name: `${t("Needs you")} · ${needing.length}` }]} />
          <List id="secrets/applications/list" name={title} items={shown} idOf={(a) => a.id} nameOf={(a) => a.name}>
            {(a) => (
              <div className="apps-row" data-testid={`apps-row-${a.id}`}>
                <span className="apps-ico" aria-hidden="true">{initials(a.name)}</span>
                <div className="apps-name"><Link id={`secrets/applications/list/${a.id}/open`} name={a.name} to={tab(a)}><b>{a.name}</b></Link>
                  <span className="small muted">{tn("{count} setting", "{count} settings", a.settings)} · {tn("{count} secret", "{count} secrets", a.secrets)}{a.subscriptions > 0 && <> · {tn("{count} subscription credential", "{count} subscription credentials", a.subscriptions)}</>}</span>
                </div>
                <div>{pill(a)}</div>
                {a.path && <code className="apps-path" title={a.path}>{a.path}</code>}
              </div>
            )}
          </List>
        </>}
      </div>
    </Section>
  );
}
