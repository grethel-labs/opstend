import { useState } from "react";
import { api, ApiError, type Job } from "../api";
import { Button, Link, List, Section, Setting, Text, type ActionResult } from "../elements";
import { useT } from "../lib";
import "./appcontrols.css";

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
    <Section id="app/secrets" name={t("Generated secrets")} sub={t("OpsTend made these when installing. Showing one is recorded in the audit log.")}>
      <div data-testid="generated-secrets">
        {generated.map((s) => (
          <Setting key={s.name} id={`app/secrets/${s.name}`} name={s.label} help={s.help || undefined} type="secret" set>
            {shown?.name === s.name && <code className="secret-value" data-testid={`secret-${s.name}`}>{shown.value}</code>}
            {shown?.name === s.name ? (
              <>
                <Button id={`app/secrets/${s.name}/copy`} name={t("Copy")} effect="look" by="person" small onPress={() => void navigator.clipboard?.writeText(shown.value)} />
                <Button id={`app/secrets/${s.name}/hide`} name={t("Hide")} effect="look" look="quiet" small onPress={() => setShown(null)} />
              </>
            ) : (
              <Button id={`app/secrets/${s.name}/reveal`} name={t("Show")} action="reveal" effect="look" by="person" small onPress={() => void reveal(s.name)} />
            )}
          </Setting>
        ))}
        {error && <div className="banner error small" role="alert">{error}</div>}
      </div>
    </Section>
  );
}

// The ports the Fetch standard blocks (https://fetch.spec.whatwg.org/#port-blocking).
const REFUSED_BY_BROWSERS = new Set([1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79,
  87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427,
  465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995,
  1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679,
  6697, 10080]);

/** Change what a person set when installing. Generated and composed secrets are not shown. */
export function AppSettings({ workload, specs, values, onStart, engine = false, services, chosen, suggested, ownMachine = false, ports = [], portsFixed = "" }: {
  workload: string; specs: SettingSpec[]; values: Record<string, unknown>; onStart: (create: () => Promise<Job>) => Promise<ActionResult>;
  engine?: boolean; // an AI engine: its model changes through the job Replace the model
  services: { name: string; memory_mb: number }[];
  chosen: Record<string, number>; // memory limits a person chose
  suggested: { name: string; memory_mb: number }[]; // the adapter's own
  ownMachine?: boolean; // a VM of its own: its memory cannot be changed yet
  ports?: { key: string; service: string; default: number; current: number; chosen: number | null }[];
  portsFixed?: string; // why none of them can be chosen
}) {
  const t = useT();
  const editable = specs.filter((s) => !s.template && !(s.type === "secret" && s.generate) && !(engine && s.name === "model"));
  const [changed, setChanged] = useState<Record<string, unknown>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [memory, setMemory] = useState<Record<string, string | null>>({}); // null: the adapter's own again
  const [numbers, setNumbers] = useState<Record<string, string | null>>({}); // ports; null: its own again
  const [untried, setUntried] = useState(false);
  const [noRoom, setNoRoom] = useState(false); // the server said a copy does not fit
  const value = (s: SettingSpec) => (s.name in changed ? changed[s.name] : (values[s.name] ?? s.default ?? ""));
  const isOn = (v: unknown) => v === true || v === "true";
  const sizes = Object.fromEntries(Object.entries(memory)
    .filter(([name, v]) => v === null || (v !== "" && Number(v) !== services.find((s) => s.name === name)?.memory_mb))
    .map(([name, v]) => [name, v === null ? null : Number(v)]));
  const moved = Object.fromEntries(Object.entries(numbers)
    .filter(([key, v]) => v === null || (v !== "" && Number(v) !== ports.find((p) => p.key === key)?.current))
    .map(([key, v]) => [key, v === null ? null : Number(v)]));
  const count = Object.keys(changed).length + Object.values(secrets).filter(Boolean).length + Object.keys(sizes).length + Object.keys(moved).length;
  const set = (name: string, v: unknown) => setChanged({ ...changed, [name]: v });
  const apply = () => onStart(async () => {
    try {
      return await api.post<Job>(`/api/workloads/${workload}/settings`, { settings: changed, secrets: Object.fromEntries(Object.entries(secrets).filter(([, v]) => v)), memory: sizes, ports: moved, allow_without_trial: noRoom && untried });
    } catch (e) {
      if (e instanceof ApiError && e.body?.no_room) setNoRoom(true);
      throw e;
    }
  });
  return (
    <Section id="app/settings" name={t("Settings")} sub={t("Changes are first tried on a copy of the data. If they fail, the application stays as it is.")}>
      {engine && (
        <Text id="app/settings/engine" name={t("Replace the model")} data-testid="engine-model-note">
          <p className="small">
            {t("The model runs as {model}. It changes through the job Replace the model, which keeps the old model answering until the new one passed its checks.", { model: String(values.model ?? "–") })}
            {" "}<Link id="app/settings/engine/replace" name={t("Replace the model")} to="/settings?tab=inference" />
          </p>
        </Text>
      )}
      <div className="app-settings">
        {editable.map((s) => {
          const common = { id: `app/settings/${s.name}`, name: s.label, help: s.help || undefined, field: `change-${s.name}`, edited: s.name in changed || !!secrets[s.name] };
          if (s.type === "secret") {
            return (
              <Setting key={s.name} {...common} type="secret" typed={secrets[s.name] ?? ""} onTyped={(v) => setSecrets({ ...secrets, [s.name]: v })}
                origin={t("Some software reads a password only at its first start; then change it in the software itself.")} />
            );
          }
          if (s.type === "boolean") return <Setting key={s.name} {...common} type="yes-no" value={isOn(value(s))} onChange={(v) => set(s.name, v)} />;
          if (s.type === "select") {
            return <Setting key={s.name} {...common} type="choice" options={s.options.map((o) => ({ value: o, name: o }))} value={String(value(s))} onChange={(v) => set(s.name, v)} />;
          }
          return <Setting key={s.name} {...common} type={s.type === "number" ? "number" : "text"} value={String(value(s))} onChange={(v: string) => set(s.name, v)} />;
        })}
      </div>
      {ownMachine ? (
        <Text id="app/settings/memory" name={t("Memory")}><p className="small muted">{t("This application has a machine of its own. Its memory cannot be changed yet.")}</p></Text>
      ) : (
        <div className="app-settings">
          {services.map((s) => {
            const own = suggested.find((x) => x.name === s.name)?.memory_mb;
            const draft = memory[s.name];
            return (
              <Setting key={s.name} id={`app/settings/memory/${s.name}`} name={t("Memory limit of {service} (MB)", { service: s.name })} field={`memory-${s.name}`}
                type="number" edited={s.name in sizes} value={draft === null ? String(own ?? "") : (draft ?? String(s.memory_mb))}
                onChange={(v: string) => setMemory({ ...memory, [s.name]: v })}
                origin={own !== undefined ? t("The application suggests {memory} MB. A change restarts it, so it is away for a moment.", { memory: own }) : undefined}>
                {s.name in chosen && draft !== null && <Button id={`app/settings/memory/${s.name}/reset`} name={t("Reset to default")} effect="look" look="quiet" small onPress={() => setMemory({ ...memory, [s.name]: null })} />}
              </Setting>
            );
          })}
          {noRoom && Object.keys(sizes).length > 0 && (
            <Setting id="app/settings/memory/untried" name={t("Change it without trying it on a copy first")} type="yes-no" value={untried} onChange={setUntried}
              help={t("For a server with no room to run a second copy. The backup made right before stays the way back.")} />
          )}
        </div>
      )}
      {ports.length > 0 && (portsFixed ? (
        <Text id="app/settings/ports" name={t("Ports")}><p className="small muted">{portsFixed}</p></Text>
      ) : (
        <div className="app-settings">
          {ports.map((p) => {
            const draft = numbers[p.key];
            return (
              <Setting key={p.key} id={`app/settings/ports/${p.key.replace("/", "-")}`} name={t("Port of {service} on the server ({port})", { service: p.service, port: p.key })} field={`port-${p.key.replace("/", "-")}`}
                type="number" edited={p.key in moved} value={draft === null ? String(p.default) : (draft ?? String(p.current))}
                onChange={(v: string) => setNumbers({ ...numbers, [p.key]: v })}
                origin={t("The application suggests {port}. A change stops it for a moment; bookmarks and apps that use the old port need the new one.", { port: p.default })}>
                {p.key.endsWith("/tcp") && REFUSED_BY_BROWSERS.has(Number(draft ?? p.current)) && <p className="small muted">{t("Browsers refuse to open web pages on port {port}.", { port: Number(draft ?? p.current) })}</p>}
                {p.chosen !== null && draft !== null && <Button id={`app/settings/ports/${p.key.replace("/", "-")}/reset`} name={t("Reset to default")} effect="look" look="quiet" small onPress={() => setNumbers({ ...numbers, [p.key]: null })} />}
              </Setting>
            );
          })}
        </div>
      ))}
      <div className="row"><Button id="app/settings/apply" name={t("Apply changes")} effect="change" disabled={count === 0 && t("Nothing is changed.")} onPress={apply} /></div>
    </Section>
  );
}

/** Maintenance commands of the software, each shown in full before it runs. */
export function AppCommands({ actions, onAction }: { actions: ActionSpec[]; onAction: (action: string, extra?: Record<string, unknown>) => Promise<ActionResult> }) {
  const t = useT();
  if (actions.length === 0) return null;
  return (
    <Section id="app/commands" name={t("Commands")} flush>
      <List id="app/commands/list" name={t("Commands")} items={actions} idOf={(a) => a.id} nameOf={(a) => a.label}>
        {(a) => (
          <div className="app-command small">
            <div className="row between"><b>{a.label}</b><Button id={`app/commands/list/${a.id}/run`} name={t("Run")} effect="change" icon="play" small onPress={() => onAction("command", { command: a.id })} /></div>
            {a.help && <span className="muted">{a.help}</span>}
            <code className="mono muted">{a.service}: {a.command.join(" ")}</code>
          </div>
        )}
      </List>
    </Section>
  );
}
