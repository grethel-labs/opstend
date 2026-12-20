import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { AllAppVersions } from "../components/AppVersions";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, useJobFlow } from "../components/ui";
import { updateProblem } from "../components/UpdateProblem";
import { useCan, useData, useLang, useT, when } from "../lib";

type Update = { id: string; target: string; kind: string; current: string; available: string; security: boolean; reboot: boolean; notes: string };
type Wave = { index: number; targets: string[]; reason: string };
type Own = { latest?: string; checked_at?: string; error?: string; versions: Record<string, string>; checking: boolean };
type Data = { opstend?: Own; updates: Update[]; waves: Wave[]; names: Record<string, string>; plan_error: string | null; next_window: string; window: { days: string[]; start: string; duration_minutes: number; timezone: string } };

export function Updates() {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, reload } = useData<Data>("/api/updates");
  const { data: hosts } = useData<Host[]>("/api/hosts");
  if (!data) return <Loading />;
  const unsure = (hosts ?? []).filter((h) => h.update_problem);
  const removes = Object.fromEntries((hosts ?? []).map((h) => [h.id, h.update_removes ?? []]));
  const groups: Record<string, Update[]> = {};
  data.updates.forEach((u) => (groups[u.target] ??= []).push(u));
  const kind: Record<string, string> = { package: t("Packages"), firmware: "Firmware", opstend: "OpsTend", app: t("Application") };
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Updates</h1>
          <p className="muted">{t("OpsTend installs security updates in the maintenance window. Everything else runs as one coordinated rollout across all systems.")}</p>
        </div>
        <div className="small muted">{t("Next maintenance window")}: <b>{new Date(data.next_window).toLocaleString(lang, { weekday: "long", hour: "2-digit", minute: "2-digit" })}</b></div>
      </div>
      {data.opstend && (data.opstend.checking || data.opstend.latest) && <OwnReleases own={data.opstend} canAct={canAct} reload={reload} />}
      <AllAppVersions />
      {unsure.length > 0 && (
        <div className="banner warn">
          <div>
            <b>{t("Updates may be missing for these systems:")}</b>
            {unsure.map((h) => <div key={h.id}><a href={`#/hosts/${encodeURIComponent(h.id)}`}>{h.name}</a>: {updateProblem(t, h)}</div>)}
          </div>
        </div>
      )}
      <div className="grid split">
        <Card title={t("Available")} flush>
          {data.updates.length === 0 && <Empty>{unsure.length ? t("No updates found.") : t("Everything is up to date.")}</Empty>}
          {Object.entries(groups).map(([target, ups]) => (
            <div key={target} className="item">
              <div className="row between"><b>{data.names[target] ?? target}</b><span className="muted small">{kind[ups[0].kind] ?? ups[0].kind}</span></div>
              {(removes[target] ?? []).length > 0 && (
                <div className="banner warn small">{t("Installing all updates removes {packages}. A person has to approve that.", { packages: removes[target].join(", ") })}</div>
              )}
              {ups.map((u) => (
                <div key={u.id} className="row small">
                  <span style={{ minWidth: 160 }}>{u.notes || (u.kind === "opstend" ? "OpsTend" : u.id)}</span>
                  <span className="mono muted">{u.current || t("new")} → {u.available}</span>
                  {u.security && <span className="pill bad plain">{t("Security")}</span>}
                  {u.reboot && <span className="pill warn plain">{t("Reboot")}</span>}
                </div>
              ))}
            </div>
          ))}
        </Card>
        <Card title={t("Coordinated rollout")} sub={t("Order that keeps quorum and updates edge devices before the core")}>
          {data.plan_error && <div className="banner warn">{data.plan_error}</div>}
          <ol className="steps">
            {data.waves.map((w) => (
              <li key={w.index}>
                <span className="dot">{w.index + 1}</span>
                <div><b>{w.targets.map((x) => data.names[x] ?? x).join(", ")}</b><div className="muted small">{w.reason}</div></div>
              </li>
            ))}
          </ol>
          {canAct && data.waves.length > 0 && (
            <button className="btn primary" style={{ marginTop: 12 }} onClick={() => flow.start(() => api.post<Job>("/api/rollouts", {}))}>
              <Icon name="refresh" />{t("Prepare rollout")}
            </button>
          )}
          <p className="muted small" style={{ marginTop: 12 }}>{t("After each wave OpsTend checks health. If a wave fails, the rollout stops and the affected system returns to its previous state.")}</p>
        </Card>
      </div>
      {flow.dialog}
    </>
  );
}

/** The newest OpsTend release, and what each node runs. */
function OwnReleases({ own, canAct, reload }: { own: Own; canAct: boolean; reload: () => void }) {
  const t = useT();
  const lang = useLang();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/updates/check");
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
    setBusy(false);
  };
  const failed = error ?? (own.error ? t("The releases could not be read: {error}", { error: own.error }) : null);
  return (
    <Card title="OpsTend" sub={own.checked_at ? t("Looked for a new release {when}.", { when: when(own.checked_at, lang) }) : t("Not looked for a new release yet.")}
      action={canAct && own.checking ? <button className="btn small" disabled={busy} onClick={check}><Icon name="refresh" size={14} />{t("Check now")}</button> : undefined}>
      <div className="stack">
        {failed && <div className="banner warn small">{failed}</div>}
        {own.latest && <div>{t("Newest release: {version}", { version: own.latest })}</div>}
        <div className="row small muted">{Object.entries(own.versions).map(([name, version]) => <span key={name}>{name}: <span className="mono">{version || "–"}</span></span>)}</div>
      </div>
    </Card>
  );
}
