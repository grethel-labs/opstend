// Pages an application brings into the web app (panel v1, docs/reference/panels.md).
// One renderer for every service: only the fixed section types and formats, every text
// as plain text, no markup or scripts of the service, and no address from it except a
// publication of the same application.
import { useState, type ReactNode } from "react";
import { api, type Job } from "../api";
import { useCan, useData, useLang, useT } from "../lib";
import { Copy } from "./Copy";
import { Card, Dialog, Empty, Loading } from "./ui";

type Format = "text" | "bool" | "number" | "datetime" | "bytes" | "list";
type Field = { key: string; label: string; format?: Format };
type RowAction = { action: string; label: string; args: Record<string, string> };
type Button = { action: string; label: string };
export type Section =
  | { type: "facts"; title: string; source: string; items: Field[] }
  | { type: "table"; title: string; source: string; key: string; columns: Field[]; row_actions: RowAction[] }
  | { type: "form"; title: string; source: string | null; submit: string }
  | { type: "actions"; title: string; actions: Button[] }
  | { type: "link"; title: string; label: string; service: string; port: number; url: string | null };
export type Schema = {
  type?: string | string[]; title?: string; description?: string; enum?: unknown[]; default?: unknown;
  properties?: Record<string, Schema>; required?: string[]; items?: Schema; format?: string;
  minimum?: number; maximum?: number; pattern?: string; maxLength?: number;
};
export type ActionInfo = { label: string; read: boolean; role: "viewer" | "operator" | "admin"; preview: boolean; input: Schema | null };
export type PanelPage = { id: string; title: string; sections: Section[] };
export type Panel = { pages: PanelPage[]; actions: Record<string, ActionInfo> };
type Start = (create: () => Promise<Job>) => void;

function bytes(value: number) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let n = value;
  let unit = 0;
  while (Math.abs(n) >= 1024 && unit < units.length - 1) {
    n /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? n : n.toFixed(n >= 100 ? 0 : 1)} ${units[unit]}`;
}

/** One value as plain text, in the reader's language. Anything unexpected is shown as it is. */
export function useShow() {
  const t = useT();
  const lang = useLang();
  return (value: unknown, format: Format = "text"): string => {
    if (value === null || value === undefined || value === "") return "–";
    if (format === "bool" && typeof value === "boolean") return value ? t("Yes") : t("No");
    if (format === "number" && typeof value === "number") return value.toLocaleString(lang);
    if (format === "bytes" && typeof value === "number") return bytes(value);
    if (format === "datetime" && typeof value === "string") {
      const d = new Date(value);
      if (!Number.isNaN(d.getTime())) return d.toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" });
    }
    if (format === "list" && Array.isArray(value)) return value.map(String).join(", ") || "–";
    return typeof value === "string" ? value : JSON.stringify(value);
  };
}

/** Whether the person may run this action: viewers read; changes need the action's role. */
function useMay() {
  const operator = useCan("operator");
  const admin = useCan("admin");
  return (info: ActionInfo | undefined) => !!info && !info.read && (info.role === "admin" ? admin : operator);
}

function useSource<T>(workload: string, source: string | null) {
  const path = source ? `/api/workloads/${encodeURIComponent(workload)}/panel/data/${encodeURIComponent(source)}` : null;
  // Read again after a job: what a panel action changed shows without a reload.
  return useData<{ data: T }>(path, ["job"]);
}

function Problem({ text }: { text: string }) {
  return <div className="banner warn small" role="status" data-testid="panel-problem">{text}</div>;
}

function FactsSection({ workload, section }: { workload: string; section: Extract<Section, { type: "facts" }> }) {
  const show = useShow();
  const agreed = useAgreed();
  const { data, error } = useSource<Record<string, unknown>>(workload, section.source);
  const values = data && typeof data.data === "object" && data.data !== null && !Array.isArray(data.data) ? data.data : null;
  return (
    <Card title={section.title || undefined}>
      {error ? <Problem text={error} /> : !data ? <Loading /> : !values ? <Problem text={agreed} /> : (
        <div className="facts"><dl>
          {section.items.map((i) => (
            <div key={i.key} style={{ display: "contents" }}><dt>{i.label}</dt><dd>{show(values[i.key], i.format)}</dd></div>
          ))}
        </dl></div>
      )}
    </Card>
  );
}

function useAgreed() {
  const t = useT();
  return t("The service did not answer as agreed.");
}

function TableSection({ workload, section, actions, ask }: {
  workload: string; section: Extract<Section, { type: "table" }>; actions: Panel["actions"];
  ask: (action: string, given: Record<string, unknown>) => void;
}) {
  const t = useT();
  const show = useShow();
  const may = useMay();
  const agreed = useAgreed();
  const { data, error } = useSource<Record<string, unknown>[]>(workload, section.source);
  const rows = data && Array.isArray(data.data) ? data.data.filter((r) => typeof r === "object" && r !== null) : null;
  const buttons = section.row_actions.filter((r) => may(actions[r.action]));
  return (
    <Card title={section.title || undefined} flush>
      {error ? <div className="body"><Problem text={error} /></div> : !data ? <Loading /> : !rows ? <div className="body"><Problem text={agreed} /></div>
        : rows.length === 0 ? <Empty>{t("Nothing here yet.")}</Empty> : (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead><tr>
                {section.columns.map((c) => <th key={c.key}>{c.label}</th>)}
                {buttons.length > 0 && <th><span className="sr-only">{t("Actions")}</span></th>}
              </tr></thead>
              <tbody>
                {rows.map((row, i) => (
                  <tr key={String(row[section.key] ?? i)}>
                    {section.columns.map((c) => <td key={c.key}>{show(row[c.key], c.format)}</td>)}
                    {buttons.length > 0 && (
                      <td><span className="row bare">
                        {buttons.map((b) => (
                          <button key={b.action} className="btn small" onClick={() => ask(b.action, Object.fromEntries(Object.entries(b.args).map(([field, column]) => [field, row[column]])))}>{b.label}</button>
                        ))}
                      </span></td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </Card>
  );
}

const kinds = (s: Schema) => (Array.isArray(s.type) ? s.type : [s.type ?? ""]);

/** Whether a field of the input schema can be edited here; anything else is shown as text. */
function editable(s: Schema) {
  const [kind] = kinds(s).filter((k) => k !== "null");
  if (s.enum) return true;
  if (kind === "array") return kinds(s.items ?? {}).includes("string") && !s.items?.enum;
  return ["string", "number", "integer", "boolean"].includes(kind ?? "");
}

/** A form from a JSON Schema: text, numbers, yes/no, choices and lists of text. */
export function SchemaForm({ schema, values, onChange }: { schema: Schema; values: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void }) {
  const t = useT();
  const fields = Object.entries(schema.properties ?? {});
  const required = new Set(schema.required ?? []);
  if (fields.length === 0) return <p className="small muted">{t("This action needs no input.")}</p>;
  const set = (key: string, value: unknown) => {
    const next = { ...values };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(next);
  };
  return (
    <div className="stack">
      {fields.map(([key, s]) => {
        const label = <>{s.title ?? key}{required.has(key) && " *"}</>;
        const help = s.description ? <span className="help">{s.description}</span> : null;
        const value = values[key];
        if (!editable(s)) {
          return (
            <div key={key} className="lbl">{label}{help}
              <pre className="cmdout" data-testid="panel-readonly">{value === undefined ? "–" : JSON.stringify(value, null, 2)}</pre>
              <span className="help">{t("This field cannot be changed here.")}</span>
            </div>
          );
        }
        const [kind] = kinds(s).filter((k) => k !== "null");
        let input: ReactNode;
        if (s.enum) {
          input = (
            <select className="field" name={key} value={value === undefined ? "" : String(value)} required={required.has(key)}
              onChange={(e) => set(key, e.target.value === "" ? undefined : s.enum!.find((x) => String(x) === e.target.value))}>
              <option value="">–</option>
              {s.enum.map((x) => <option key={String(x)} value={String(x)}>{String(x)}</option>)}
            </select>
          );
        } else if (kind === "boolean") {
          return (
            <label key={key} className="row bare small"><input type="checkbox" name={key} checked={value === true} onChange={(e) => set(key, e.target.checked)} />{label}{help}</label>
          );
        } else if (kind === "number" || kind === "integer") {
          input = (
            <input className="field" type="number" name={key} min={s.minimum} max={s.maximum} step={kind === "integer" ? 1 : "any"}
              required={required.has(key)} value={typeof value === "number" ? value : ""}
              onChange={(e) => set(key, e.target.value === "" ? undefined : kind === "integer" ? Math.trunc(Number(e.target.value)) : Number(e.target.value))} />
          );
        } else if (kind === "array") {
          input = (
            <textarea className="field" name={key} rows={4} value={Array.isArray(value) ? value.join("\n") : ""}
              onChange={(e) => set(key, e.target.value.split("\n").map((x) => x.trim()).filter(Boolean))} />
          );
        } else {
          const secret = s.format === "password" || (s as { writeOnly?: boolean }).writeOnly === true;
          input = (
            <input className="field" name={key} type={secret ? "password" : "text"} autoComplete={secret ? "new-password" : "off"}
              maxLength={s.maxLength} required={required.has(key)} value={typeof value === "string" ? value : ""}
              onChange={(e) => set(key, e.target.value === "" ? undefined : e.target.value)} />
          );
        }
        return <label key={key} className="lbl">{label}{help}{kind === "array" && <span className="help">{t("One per line.")}</span>}{input}</label>;
      })}
    </div>
  );
}

function FormSection({ workload, section, actions, start }: {
  workload: string; section: Extract<Section, { type: "form" }>; actions: Panel["actions"]; start: Start;
}) {
  const t = useT();
  const may = useMay();
  const agreed = useAgreed();
  const info = actions[section.submit];
  const { data, error } = useSource<Record<string, unknown>>(workload, section.source);
  const [edited, setEdited] = useState<Record<string, unknown> | null>(null);
  const current = data && typeof data.data === "object" && data.data !== null && !Array.isArray(data.data) ? data.data : null;
  const values = edited ?? current ?? {};
  const allowed = may(info);
  return (
    <Card title={section.title || info?.label}>
      {error ? <Problem text={error} /> : section.source && !data ? <Loading /> : section.source && !current ? <Problem text={agreed} /> : (
        <form className="stack" onSubmit={(e) => {
          e.preventDefault();
          start(() => api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/panel/actions/${encodeURIComponent(section.submit)}`, { input: values }));
        }}>
          <fieldset className="bare stack" disabled={!allowed}>
            <SchemaForm schema={info?.input ?? {}} values={values} onChange={setEdited} />
          </fieldset>
          {allowed && <div className="row bare"><button className="btn primary">{t("Prepare the change")}</button>{edited && <button type="button" className="btn" onClick={() => setEdited(null)}>{t("Undo")}</button>}</div>}
        </form>
      )}
    </Card>
  );
}

/** The pages of an application's panel: one tab each on the application's page. */
export function PanelView({ workload, panel, page, start }: { workload: string; panel: Panel; page: PanelPage; start: Start }) {
  const t = useT();
  const may = useMay();
  const [asking, setAsking] = useState<{ action: string; values: Record<string, unknown> } | null>(null);
  const run = (action: string, given: Record<string, unknown>) =>
    start(() => api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/panel/actions/${encodeURIComponent(action)}`, { input: given }));
  // A button asks for the action's input first, unless the row gives all it needs.
  const ask = (action: string, given: Record<string, unknown>) => {
    const schema = panel.actions[action]?.input;
    const fields = Object.keys(schema?.properties ?? {});
    if (fields.every((f) => f in given)) run(action, given);
    else setAsking({ action, values: { ...defaults(schema), ...given } });
  };
  const info = asking ? panel.actions[asking.action] : undefined;
  return (
    <div className="grid" data-testid={`panel-page-${page.id}`}>
      {page.sections.map((section, i) => {
        if (section.type === "facts") return <FactsSection key={i} workload={workload} section={section} />;
        if (section.type === "table") return <TableSection key={i} workload={workload} section={section} actions={panel.actions} ask={ask} />;
        if (section.type === "form") return <FormSection key={i} workload={workload} section={section} actions={panel.actions} start={start} />;
        if (section.type === "actions") {
          const buttons = section.actions.filter((b) => may(panel.actions[b.action]));
          if (buttons.length === 0) return null;
          return (
            <Card key={i} title={section.title || undefined}>
              <div className="row bare wrap">
                {buttons.map((b) => <button key={b.action} className="btn" onClick={() => ask(b.action, {})}>{b.label}</button>)}
              </div>
            </Card>
          );
        }
        if (section.type === "link") {
          return (
            <Card key={i} title={section.title || undefined}>
              {section.url
                ? <a className="btn" href={section.url} target="_blank" rel="noreferrer noopener">{section.label}</a>
                : <p className="small muted">{t("Its own interface opens here once one of its ports is published.")}</p>}
            </Card>
          );
        }
        return null;
      })}
      <Dialog open={asking !== null} onClose={() => setAsking(null)} title={info?.label ?? ""}
        footer={<>
          <button className="btn" onClick={() => setAsking(null)}>{t("Cancel")}</button>
          <button className="btn primary" onClick={() => { if (asking) run(asking.action, asking.values); setAsking(null); }}>{t("Create preview")}</button>
        </>}>
        {asking && info && <SchemaForm schema={info.input ?? {}} values={asking.values} onChange={(values) => setAsking({ ...asking, values })} />}
      </Dialog>
    </div>
  );
}

function defaults(schema: Schema | null | undefined) {
  return Object.fromEntries(Object.entries(schema?.properties ?? {}).filter(([, s]) => s.default !== undefined).map(([k, s]) => [k, s.default]));
}

/** The result of a panel action in its job: what the service returned, and values it
 * marked secret, which can be shown exactly once. */
export function PanelResult({ job, output }: { job: Job; output: Record<string, unknown> }) {
  const t = useT();
  const [shown, setShown] = useState<Record<string, unknown> | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const secret = Array.isArray(output.secret) ? output.secret.map(String) : [];
  const data = output.data;
  return (
    <div className="stack small" data-testid="panel-result">
      {data !== undefined && data !== null && <pre className="cmdout" aria-label={t("Result")}>{typeof data === "string" ? data : JSON.stringify(data, null, 2)}</pre>}
      {secret.length > 0 && job.state === "succeeded" && !shown && (
        <div className="banner">
          <span>{t("The service made values that are shown only once: {keys}. OpsTend keeps no copy.", { keys: secret.join(", ") })}</span>
          <button className="btn small primary" onClick={async () => {
            setProblem(null);
            try {
              setShown((await api.get<{ data: Record<string, unknown> }>(`/api/jobs/${encodeURIComponent(job.id)}/panel-result`)).data);
            } catch (e) {
              setProblem(String((e as Error).message));
            }
          }}>{t("Show once")}</button>
        </div>
      )}
      {problem && <div className="banner warn">{problem}</div>}
      {shown && (
        <div className="stack" data-testid="panel-secret">
          <div className="banner warn">{t("Copy it now: it is not shown again.")}</div>
          {Object.entries(shown).map(([key, value]) => (
            <div key={key}><b>{key}</b><Copy value={typeof value === "string" ? value : JSON.stringify(value)} label={key} /></div>
          ))}
        </div>
      )}
    </div>
  );
}
