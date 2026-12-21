import { useState } from "react";
import { api, type Job } from "../api";
import { Card } from "./ui";
import { Icon } from "./Icon";
import { href, useT } from "../lib";

export type SettingSpec = {
  name: string; label: string; type: "string" | "number" | "boolean" | "secret" | "select"; help: string; options: string[];
  required: boolean; default: unknown; generate?: boolean; template?: string | null;
  // Filled from a subscription credential of the household or a person.
  subscription?: { service: string; field: string } | null;
};
export type ActionSpec = {
  id: string; label: string; help: string; service: string; command: string[];
  // Panel v1: such an action runs on the application's own pages, never as a plain command.
  read?: boolean; input?: unknown; role?: string; preview?: boolean; secret?: string[];
};

/** Whether an action belongs to the application's pages (panel) rather than its commands. */
export const inPanel = (a: ActionSpec) => !!(a.read || a.input || (a.role && a.role !== "operator") || a.preview || a.secret?.length);

/** An adapter's check: on a port of a service, or a command run in its container. */
export type CheckSpec = { name: string; service?: string; port?: number | null; path?: string; command?: string[] | null };

/** Where a check looks, in a few words. */
export function checkTarget(t: ReturnType<typeof useT>, c: CheckSpec): string {
  if (c.command?.length) return t("{service}: command {command}", { service: c.service ?? "", command: c.command.join(" ") });
  if (c.port) return t("{service}: port {port}", { service: c.service ?? "", port: c.port });
  return c.service ?? "";
}

/** Secrets OpsTend generated, such as the password of an application's own page: shown to
 * an administrator on request, one at a time; each time is recorded. */
export function GeneratedSecrets({ workload, specs }: { workload: string; specs: SettingSpec[] }) {
  const t = useT();
  const generated = specs.filter((s) => s.type === "secret" && s.generate && !s.template);
  const [shown, setShown] = useState<{ name: string; value: string } | null>(null);
  const [error, setError] = useState("");
  if (generated.length === 0) return null;
  async function reveal(name: string) {
    setError("");
    try {
      setShown(await api.post<{ name: string; value: string }>(`/api/workloads/${workload}/secrets/${encodeURIComponent(name)}/reveal`, {}));
    } catch (e) {
      setShown(null);
      setError((e as Error).message);
    }
  }
  return (
    <Card title={t("Generated secrets")} sub={t("OpsTend made these when installing. Showing one is recorded in the audit log.")}>
      <div className="stack" data-testid="generated-secrets">
        {generated.map((s) => (
          <div key={s.name} className="row">
            <div style={{ flex: 1, minWidth: 0 }}>
              <b>{s.label}</b>
              {s.help && <div className="small muted">{s.help}</div>}
              {shown?.name === s.name && <code className="secret-value" data-testid={`secret-${s.name}`}>{shown.value}</code>}
            </div>
            {shown?.name === s.name ? (
              <>
                <button type="button" className="btn small" onClick={() => void navigator.clipboard?.writeText(shown.value)}>{t("Copy")}</button>
                <button type="button" className="btn small ghost" onClick={() => setShown(null)}>{t("Hide")}</button>
              </>
            ) : (
              <button type="button" className="btn small" name={`reveal-${s.name}`} onClick={() => void reveal(s.name)}>{t("Show")}</button>
            )}
          </div>
        ))}
        {error && <div className="banner error small" role="alert">{error}</div>}
      </div>
    </Card>
  );
}

/** Change what a person set when installing. Generated and composed secrets are not shown. */
export function AppSettings({ workload, specs, values, onStart, engine = false }: {
  workload: string; specs: SettingSpec[]; values: Record<string, unknown>; onStart: (create: () => Promise<Job>) => void;
  engine?: boolean; // an AI engine: its model changes through the job Replace the model
}) {
  const t = useT();
  const editable = specs.filter((s) => !s.template && !(s.type === "secret" && s.generate) && !(engine && s.name === "model"));
  const [changed, setChanged] = useState<Record<string, unknown>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  if (editable.length === 0) return null;
  const value = (s: SettingSpec) => (s.name in changed ? changed[s.name] : (values[s.name] ?? s.default ?? ""));
  const isOn = (v: unknown) => v === true || v === "true";
  const dirty = Object.keys(changed).length > 0 || Object.values(secrets).some(Boolean);
  const set = (name: string, v: unknown) => setChanged({ ...changed, [name]: v });
  return (
    <Card title={<span data-zorec="application-settings">{t("Settings")}</span>} sub={t("Changes are first tried on a copy of the data. If they fail, the application stays as it is.")}>
      <form className="grid" onSubmit={(e) => { e.preventDefault(); onStart(() => api.post<Job>(`/api/workloads/${workload}/settings`, { settings: changed, secrets: Object.fromEntries(Object.entries(secrets).filter(([, v]) => v)) })); }}>
        {engine && (
          <p className="small" data-testid="engine-model-note">
            {t("The model runs as {model}. It changes through the job Replace the model, which keeps the old model answering until the new one passed its checks.", { model: String(values.model ?? "–") })}
            {" "}<a href={href("/settings?tab=inference")}>{t("Replace the model")}</a>
          </p>
        )}
        <div className="grid cols-2">
          {editable.map((s) => (
            <label key={s.name} className="lbl">{s.label}
              {s.help && <span className="help">{s.help}</span>}
              {s.type === "secret" ? (
                <><input className="field" type="password" autoComplete="new-password" name={`change-${s.name}`} placeholder={t("unchanged")} value={secrets[s.name] ?? ""} onChange={(e) => setSecrets({ ...secrets, [s.name]: e.target.value })} />
                  <span className="help">{t("Some software reads a password only at its first start; then change it in the software itself.")}</span></>
              ) : s.type === "boolean" ? (
                <input type="checkbox" name={`change-${s.name}`} data-zorec={`application-setting-${workload}-${s.name}`} data-zorec-kind="boolean" checked={isOn(value(s))} onChange={(e) => set(s.name, e.target.checked)} />
              ) : s.type === "select" ? (
                <select className="field" name={`change-${s.name}`} data-zorec={`application-setting-${workload}-${s.name}`} data-zorec-kind="select" value={String(value(s))} onChange={(e) => set(s.name, e.target.value)}>{s.options.map((o) => <option key={o}>{o}</option>)}</select>
              ) : (
                <input className="field" name={`change-${s.name}`} data-zorec={`application-setting-${workload}-${s.name}`} data-zorec-kind={s.type} value={String(value(s))} onChange={(e) => set(s.name, e.target.value)} />
              )}
            </label>
          ))}
        </div>
        <div className="row"><button className="btn" disabled={!dirty}>{t("Apply changes")}</button></div>
      </form>
    </Card>
  );
}

/** Maintenance commands of the software, each shown in full before it runs. */
export function AppCommands({ actions, onAction }: { actions: ActionSpec[]; onAction: (action: string, extra?: Record<string, unknown>) => void }) {
  const t = useT();
  if (actions.length === 0) return null;
  return (
    <Card title={t("Commands")} flush>
      {actions.map((a) => (
        <div key={a.id} className="item small">
          <div className="row between"><b>{a.label}</b><button className="btn small" onClick={() => onAction("command", { command: a.id })}><Icon name="play" size={14} />{t("Run")}</button></div>
          {a.help && <span className="muted">{a.help}</span>}
          <code className="mono muted" style={{ overflowWrap: "anywhere" }}>{a.service}: {a.command.join(" ")}</code>
        </div>
      ))}
    </Card>
  );
}
