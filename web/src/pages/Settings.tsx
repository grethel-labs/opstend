import { ModelService } from "./ModelService";
import { SecretsSettings } from "./SecretsSettings";
import { LANGUAGES } from "../languages";
import { useEffect, useState, type InputHTMLAttributes } from "react";
import { api, type Session } from "../api";
import { Icon } from "../components/Icon";
import { SystemApprovals } from "../components/SystemApprovals";
import { Card, Loading } from "../components/ui";
import { go, useCan, useData, useIsland, useLang, useRoute, useSession, useT, type Theme } from "../lib";
import { AiSettings } from "./AiSettings";
import { ApiAccess } from "./ApiAccess";
import { Integrations } from "./Integrations";
import { Notifications } from "./Notifications";
import { StorageSettings } from "./Storage";
import { PublicEntrySettings } from "./PublicEntry";
import { OwnBackup } from "./OwnBackup";
import { Recovery } from "./Recovery";
import { ChangePassword, SignInSecurity } from "./SignInSecurity";
import { Users } from "./Users";

type Policy = {
  autonomy: Record<string, "observe" | "propose" | "auto">;
  budget: { max_actions: number; per_minutes: number; cooldown_minutes: number };
  window: { name: string; days: string[]; start: string; duration_minutes: number; timezone: string };
  kill_switch: boolean;
  require_backup_before_disruptive: boolean;
  security_updates: SecurityUpdates;
  island_backups: boolean;
};

type SecurityUpdates = {
  timing: "at_once" | "exploited_at_once" | "in_window";
  min_severity: "high" | "critical" | null;
  min_epss: number | null;
};

// EPSS probabilities offered as a threshold; a value set through the API is offered too.
const EPSS_STEPS = [0.01, 0.05, 0.1, 0.2, 0.5];

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

// A save sends the whole policy, so the saves have to arrive in the order they were made:
// two requests under way at once can overtake each other, and the older rules would win.
// Outside the component, so that it also holds when the page is left and opened again.
let lastWrite: Promise<unknown> = Promise.resolve();

function inTurn<T>(write: () => Promise<T>): Promise<T> {
  const next = lastWrite.then(write);
  lastWrite = next.catch(() => undefined); // a refused save does not stop the next one
  return next;
}

export function Settings({ theme, setTheme }: { theme: Theme; setTheme: (t: Theme) => void }) {
  const t = useT();
  const lang = useLang();
  const { refresh } = useSession();
  const blocked = useIsland();
  // Cut off from the cluster, the rules stay as they were replicated last.
  const isAdmin = useCan("admin") && blocked === null;
  const route = useRoute();
  const asked = route.params.get("tab") ?? "automation";
  const tab = asked === "offsite" ? "storage" : asked; // the old link
  const { data, reload } = useData<Policy>("/api/policy", []);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  useEffect(() => setPolicy(data), [data]);
  if (!policy) return <Loading />;

  const cats: [string, string, string?][] = [
    ["restart", t("Restart services")],
    ["reschedule", t("Move roles and workloads")],
    ["patch", t("Security updates")],
    ["upgrade", t("Feature updates and firmware")],
    ["quarantine", t("Take exposed services offline")],
    ["network", t("Network changes")],
    ["deploy", t("Create and change services")],
    ["backup", t("Backups")],
    ["power", t("Power actions")],
    ["sandbox", t("Remove expired sandboxes")],
    ["system", t("Set up and repair system services"), t("The services OpsTend itself needs, such as the one for vulnerability data: install them, connect to them again after a move, and repair them.")],
    ["maintenance", t("Maintain OpsTend's helper containers"), t("Settings of the containers OpsTend runs beside your applications, such as the port forwarders, that can only change by making the container anew. Always in the maintenance window.")],
  ];
  const presets: { id: string; title: string; text: string; icon: string }[] = [
    { id: "careful", title: t("Careful"), text: t("OpsTend prepares everything and waits for you, also before it sets up the system services for secrets and vulnerability data. Only expired sandboxes are removed."), icon: "eye" },
    { id: "balanced", title: t("Balanced"), text: t("Self-healing, security patches and backups run on their own. Everything else waits for you."), icon: "shield" },
    { id: "full", title: t("Full automation"), text: t("Everything runs on its own within the maintenance window, budgets and the kill switch. Zorec may act on its own."), icon: "spark" },
  ];
  const presetOf = (p: Policy) =>
    Object.values(p.autonomy).every((v) => v === "auto") ? "full"
      : Object.entries(p.autonomy).every(([k, v]) => v === (k === "sandbox" ? "auto" : "propose")) ? "careful"
        : p.autonomy.patch === "auto" && p.autonomy.upgrade === "propose" ? "balanced" : null;
  async function applyPreset(id: string) {
    try {
      await inTurn(() => api.post("/api/policy/preset", { preset: id }));
      reload();
      setSaved(t("Saved"));
    } catch (e) {
      setSaved(String((e as Error).message));
    }
    window.setTimeout(() => setSaved(null), 2500);
  }
  // Monday first; 1 January 2024 was a Monday.
  const dayNames = Array.from({ length: 7 }, (_, i) => new Intl.DateTimeFormat(lang, { weekday: "short" }).format(new Date(2024, 0, 1 + i)));

  async function save(next: Policy) {
    setPolicy(next);
    try {
      await inTurn(() => api.put("/api/policy", next));
      setSaved(t("Saved"));
    } catch (e) {
      reload(); // show what holds, not what was asked for
      setSaved(String((e as Error).message));
    }
    window.setTimeout(() => setSaved(null), 2500);
  }

  return (
    <>
      <div className="page-head">
        <div><h1>{t("Settings")}</h1></div>
        {saved && <span className="pill ok">{saved}</span>}
      </div>
      <div className="tabs" role="tablist">
        {([["automation", t("Automation")], ["ai", t("Zorec & AI")], ...(isAdmin ? [["inference", "Inference"]] : []), ["connections", t("Connections")], ["api", t("API access")], ["notifications", t("Notifications")], ["secrets", t("Secrets")], ["entry", t("Public access")], ["users", t("Accounts")], ["signin", t("Sign-in security")], ["recovery", t("OpsTend backup")], ["storage", t("Storage")], ["general", t("Appearance and language")]] as const).map(([id, label]) => (
          <button key={id} role="tab" aria-selected={tab === id} onClick={() => go(`/settings?tab=${id}`)}>{label}</button>
        ))}
      </div>
      {tab === "ai" && <AiSettings />}
      {tab === "inference" && isAdmin && <ModelService guided />}
      {tab === "connections" && <Integrations />}
      {tab === "api" && <ApiAccess />}
      {tab === "signin" && <><ChangePassword /><SignInSecurity /></>}
      {tab === "users" && <Users />}
      {tab === "recovery" && <><OwnBackup /><Recovery /></>}
      {tab === "storage" && <StorageSettings />}
      {tab === "notifications" && <Notifications />}
      {tab === "secrets" && <SecretsSettings />}
      {tab === "entry" && <PublicEntrySettings />}
      {tab === "automation" && <>
      {blocked && <div className="banner" role="note">{blocked}</div>}
      <div className="preset-grid three" data-zorec="automation-presets">
        {presets.map((p) => (
          <button key={p.id} className={`preset${presetOf(policy) === p.id ? " selected" : ""}${p.id === "full" ? " bold" : ""}`} disabled={!isAdmin}
            aria-pressed={presetOf(policy) === p.id} onClick={() => applyPreset(p.id)} data-zorec={`preset-${p.id}`}>
            <span className="row"><Icon name={p.icon} /><b>{p.title}</b></span>
            <span className="small">{p.text}</span>
          </button>
        ))}
      </div>
      {presetOf(policy) === "careful" && <SystemApprovals always />}
      <Card title={t("Automation kill switch")} sub={t("Pauses all automatic changes. Observation and insights continue.")}>
        <label className="chk"><input type="checkbox" disabled={!isAdmin} checked={policy.kill_switch} onChange={(e) => save({ ...policy, kill_switch: e.target.checked })} />
          {policy.kill_switch ? t("Automation is paused") : t("Automation is active")}</label>
      </Card>
      <Card title={t("When a node is cut off from the cluster")} sub={t("It restarts and repairs the applications of its own machine within these rules, and records what it does.")}>
        <label className="chk"><input type="checkbox" disabled={!isAdmin} checked={policy.island_backups} onChange={(e) => save({ ...policy, island_backups: e.target.checked })} />
          {t("Back up its applications to the same machine meanwhile")}</label>
        <p className="small muted">{t("Off by default: a copy on the same machine does not protect against losing the machine, it takes room there, and the application stops for a moment as with every backup. It helps when a node can be cut off for days.")}</p>
      </Card>
      <Card title={t("What OpsTend may do on its own")} flush>
        <div className="table-wrap" tabIndex={0}><table>
          <thead><tr><th>{t("Area")}</th><th>{t("Behavior")}</th></tr></thead>
          <tbody>{cats.map(([k, label, help]) => (
            <tr key={k}><td>{label}{help && <div className="small muted">{help}</div>}</td><td>
              <div className="seg" role="group" aria-label={label}>
                {(["observe", "propose", "auto"] as const).map((lvl) => (
                  <button key={lvl} disabled={!isAdmin} aria-pressed={policy.autonomy[k] === lvl} onClick={() => save({ ...policy, autonomy: { ...policy.autonomy, [k]: lvl } })}>
                    {{ observe: t("Report only"), propose: t("Propose"), auto: t("Do it") }[lvl]}
                  </button>
                ))}
              </div>
            </td></tr>
          ))}</tbody>
        </table></div>
      </Card>
      <div className="grid cols-2">
        <Card title={t("Maintenance window")} sub={t("Reboots and updates start only here – except for acute risk.")}>
          <div className="stack">
            <div className="row">{DAYS.map((d, i) => (
              <label key={d} className="chk"><input type="checkbox" disabled={!isAdmin} checked={policy.window.days.includes(d)} onChange={(e) => {
                const days = e.target.checked ? [...policy.window.days, d] : policy.window.days.filter((x) => x !== d);
                if (days.length) save({ ...policy, window: { ...policy.window, days } });
              }} />{dayNames[i]}</label>
            ))}</div>
            <div className="row">
              <label className="lbl">{t("Start")}<Typed type="time" disabled={!isAdmin} value={policy.window.start.slice(0, 5)} onSave={(start) => save({ ...policy, window: { ...policy.window, start } })} /></label>
              <label className="lbl">{t("Duration (minutes)")}<Typed type="number" min={15} max={720} step={15} disabled={!isAdmin} value={policy.window.duration_minutes} onSave={(n) => save({ ...policy, window: { ...policy.window, duration_minutes: Number(n) } })} /></label>
            </div>
            <span className="muted small">{policy.window.timezone}</span>
          </div>
        </Card>
        <SecurityUpdatesCard value={policy.security_updates} disabled={!isAdmin}
          onChange={(security_updates) => save({ ...policy, security_updates })} />
        <Card title={t("Loop limits")} sub={t("How often OpsTend may touch the same target before it asks you.")}>
          <div className="row">
            <label className="lbl">{t("At most")}<Typed type="number" min={1} max={10} disabled={!isAdmin} value={policy.budget.max_actions} onSave={(n) => save({ ...policy, budget: { ...policy.budget, max_actions: Number(n) } })} /></label>
            <label className="lbl">{t("per minutes")}<Typed type="number" min={10} max={1440} disabled={!isAdmin} value={policy.budget.per_minutes} onSave={(n) => save({ ...policy, budget: { ...policy.budget, per_minutes: Number(n) } })} /></label>
            <label className="lbl">{t("Cooldown (min)")}<Typed type="number" min={0} max={240} disabled={!isAdmin} value={policy.budget.cooldown_minutes} onSave={(n) => save({ ...policy, budget: { ...policy.budget, cooldown_minutes: Number(n) } })} /></label>
          </div>
        </Card>
      </div>
      </>}
      {tab === "general" && <Card title={t("Appearance and language")}>
        <div className="row">
          <div className="seg" role="group" aria-label={t("Theme")}>
            {(["system", "light", "dark"] as Theme[]).map((x) => <button key={x} aria-pressed={theme === x} onClick={() => setTheme(x)}>{{ system: t("System"), light: t("Light"), dark: t("Dark") }[x]}</button>)}
          </div>
          <label className="row small">
            <span className="muted">{t("Language")}</span>
            {/* A list, not buttons: five names do not fit side by side on a phone. */}
            <select className="field" name="language" value={lang} onChange={(e) => api.put<Session>("/api/session/lang", { lang: e.target.value }).then(refresh)}>
              {LANGUAGES.map((l) => <option key={l.code} value={l.code} lang={l.code}>{l.name}</option>)}
            </select>
          </label>
          <button className="btn ghost" onClick={() => api.del("/api/session").then(refresh)}>{t("Sign out")}</button>
        </div>
      </Card>}
    </>
  );
}

/** A field that is saved when the person is done with it (on leaving it, or Enter), not with
 * every key: each save opens a preview. Escape takes back what was typed. */
function Typed({ value, onSave, ...rest }: Omit<InputHTMLAttributes<HTMLInputElement>, "value"> & { value: string | number; onSave: (text: string) => void }) {
  const [text, setText] = useState<string | null>(null);
  const done = () => {
    if (text && text !== String(value)) onSave(text);
    setText(null);
  };
  return <input className="field" {...rest} value={text ?? value} onChange={(e) => setText(e.target.value)} onBlur={done} onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); if (e.key === "Escape") setText(null); }} />;
}

/** When security updates install: at once, known exploited at once (default), or all in
 * the maintenance window; with an optional threshold that also counts as at once. */
function SecurityUpdatesCard({ value, disabled, onChange }: {
  value: SecurityUpdates; disabled: boolean; onChange: (next: SecurityUpdates) => void;
}) {
  const t = useT();
  const lang = useLang();
  const percent = new Intl.NumberFormat(lang, { style: "percent", maximumFractionDigits: 1 });
  const modes = [
    { id: "at_once", label: t("Install at once"), text: t("Every security update runs when it is found, without waiting for the maintenance window.") },
    { id: "exploited_at_once", label: t("Known exploited at once, the rest in the window"), text: t("Fixes of flaws that are known to be exploited run at once; the others wait for the maintenance window.") },
    { id: "in_window", label: t("All in the window"), text: t("Every security update waits for the maintenance window, even fixes of flaws that are known to be exploited.") },
  ] as const;
  const steps = [...new Set([...EPSS_STEPS, ...(value.min_epss != null ? [value.min_epss] : [])])].sort((a, b) => a - b);
  return (
    <Card title={t("Security updates")} sub={t("When security updates of machines and applications install. Autonomy, loop limits and the kill switch still apply.")}>
      <div className="stack" data-testid="security-updates">
        <div className="stack" role="radiogroup" aria-label={t("When security updates install")}>
          {modes.map((m) => (
            <label key={m.id} className="chk choice">
              <input type="radio" name="security-timing" value={m.id} disabled={disabled} checked={value.timing === m.id}
                onChange={() => onChange({ ...value, timing: m.id })} />
              <span className="stack"><span>{m.label}</span><span className="small muted">{m.text}</span></span>
            </label>
          ))}
        </div>
        {value.timing === "in_window" && <div className="banner warn small" role="note">
          {t("Risk: a flaw that attackers already use stays open until the next maintenance window, with a weekly window up to seven days. An application that the internet reaches and that has such a flaw still loses its public access at once: that is protection, not an update, and does not depend on this setting.")}
        </div>}
        {value.timing === "exploited_at_once" && <div className="row">
          <label className="lbl">{t("Also at once from severity")}
            <select className="field" name="security-min-severity" disabled={disabled} value={value.min_severity ?? ""}
              onChange={(e) => onChange({ ...value, min_severity: (e.target.value || null) as SecurityUpdates["min_severity"] })}>
              <option value="">{t("Off")}</option>
              <option value="critical">{t("Critical")}</option>
              <option value="high">{t("High or critical")}</option>
            </select>
          </label>
          <label className="lbl">{t("Also at once from EPSS")}
            <select className="field" name="security-min-epss" disabled={disabled} value={value.min_epss ?? ""}
              onChange={(e) => onChange({ ...value, min_epss: e.target.value ? Number(e.target.value) : null })}>
              <option value="">{t("Off")}</option>
              {steps.map((x) => <option key={x} value={x}>{t("{chance} chance of being exploited soon", { chance: percent.format(x) })}</option>)}
            </select>
          </label>
        </div>}
        <span className="muted small">
          {value.timing === "at_once"
            ? t("A reboot that a security update needs is proposed at once as well, unless it would leave too few controllers to decide; then it waits for the maintenance window.")
            : t("A reboot that a security update needs is proposed for the maintenance window.")}
        </span>
      </div>
    </Card>
  );
}
