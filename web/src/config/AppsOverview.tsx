import { useState } from "react";
import { Card, Pill } from "../components/ui";
import { href, useT, useTn } from "../lib";
import { initials, ordered, useAppsSecrets, type AppSecrets } from "./apps";

/** Settings → Secrets, section Applications: what each application holds in OpenBao, what needs a person. */
export function AppsOverview() {
  const t = useT();
  const tn = useTn();
  const state = useAppsSecrets();
  const [only, setOnly] = useState(false);
  if (state.status === "absent" || state.status === "loading") return null;
  const title = t("Applications");
  const sub = t("What each application holds in OpenBao and whether something is missing. Names only, never values.");
  if (!state.data) {
    return <Card title={title} sub={sub}><div data-testid="secrets-applications"><div className="banner warn" role="alert">{state.error}</div></div></Card>;
  }
  const apps = state.data.applications;
  const needing = apps.filter((a) => a.state === "needs_you");
  const sum = (key: "secrets" | "subscriptions") => apps.reduce((n, a) => n + a[key], 0);
  // A row without a path keeps its secrets outside OpenBao (OpenBao's own access data); not counted as in OpenBao.
  const inOpenbao = apps.reduce((n, a) => n + (a.path ? a.secrets : 0), 0);
  const shown = ordered(only ? needing : apps);
  const pill = (a: AppSecrets) => a.state === "complete" ? <Pill state="ok">{t("Complete")}</Pill>
    : a.state === "waits" ? <Pill state="scheduled">{t("Waits for OpenBao")}</Pill>
      : <Pill state="warning">{tn("{count} thing needs you", "{count} things need you", a.needs.length)}</Pill>;
  const tab = (a: AppSecrets) => href(`/apps/${encodeURIComponent(a.id)}?tab=config`);
  return (
    <Card title={title} sub={sub}>
      <div className="stack apps-secrets" data-testid="secrets-applications">
        {state.error && <div className="banner warn small" role="alert">{state.error}</div>}
        {apps.length === 0 ? <div className="empty">{t("No application keeps values here yet.")}</div> : <>
          <div className="apps-tiles">
            <div className="apps-tile" data-testid="tile-applications"><b>{apps.length}</b><span>{t("applications")}</span></div>
            <div className="apps-tile" data-testid="tile-secrets"><b>{inOpenbao}</b><span>{t("secrets in OpenBao")}</span></div>
            <div className="apps-tile" data-testid="tile-subscriptions"><b>{sum("subscriptions")}</b><span>{t("subscription credentials in use")}</span></div>
            <div className={`apps-tile${needing.length ? " warn" : ""}`} data-testid="tile-needs"><b>{needing.length}</b><span>{t("need you")}</span></div>
          </div>
          {needing.length > 0 && (
            <div className="stack">
              <h3>{t("Needs you")}</h3>
              <ul className="apps-needs" data-testid="apps-needs">
                {needing.flatMap((a) => a.needs.map((n) => (
                  <li key={`${a.id}:${n.name}`}><b>{a.name}</b>: {n.text} <a href={tab(a)}>{t("Open")}</a></li>
                )))}
              </ul>
            </div>
          )}
          <div className="chips" role="group" aria-label={t("Show")}>
            <button type="button" aria-pressed={!only} onClick={() => setOnly(false)}>{t("All")} · {apps.length}</button>
            <button type="button" aria-pressed={only} onClick={() => setOnly(true)}>{t("Needs you")} · {needing.length}</button>
          </div>
          <div className="apps-rows">
            {shown.map((a) => (
              <div key={a.id} className="apps-row" data-testid={`apps-row-${a.id}`}>
                <span className="apps-ico" aria-hidden="true">{initials(a.name)}</span>
                <div className="apps-name"><a href={tab(a)}><b>{a.name}</b></a>
                  <span className="small muted">{tn("{count} setting", "{count} settings", a.settings)} · {tn("{count} secret", "{count} secrets", a.secrets)}{a.subscriptions > 0 && <> · {tn("{count} subscription credential", "{count} subscription credentials", a.subscriptions)}</>}</span>
                </div>
                <div>{pill(a)}</div>
                {a.path && <code className="apps-path" title={a.path}>{a.path}</code>}
              </div>
            ))}
          </div>
        </>}
      </div>
    </Card>
  );
}
