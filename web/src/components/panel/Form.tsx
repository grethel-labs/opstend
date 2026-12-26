// The fields of an action, from its JSON Schema, and the form of a panel.
import { useState } from "react";
import { api, type Job } from "../../api";
import { Button, Choice, Field, Section, Switch, Text, type ActionResult } from "../../elements";
import { useT } from "../../lib";
import { Loading } from "../Loading";
import { Problem, useAgreed, useMay, useSettled, useSource, type Turn } from "./common";
import type { ActionInfo, Schema, Section as Said, Start } from "./types";

const kinds = (s: Schema) => (Array.isArray(s.type) ? s.type : [s.type ?? ""]);

/** Whether a field of the input schema can be edited here; anything else is shown as text. */
function editable(s: Schema) {
  const [kind] = kinds(s).filter((k) => k !== "null");
  if (s.enum) return true;
  if (kind === "array") return kinds(s.items ?? {}).includes("string") && !s.items?.enum;
  return ["string", "number", "integer", "boolean"].includes(kind ?? "");
}

const lines = (text: string) => text.split("\n").map((x) => x.trim()).filter(Boolean);

/** A list of texts, one a line. What is typed stays as typed; the list is taken from it. */
function Lines({ value, onChange, ...field }: Omit<Parameters<typeof Field>[0], "value" | "onChange"> & { value: string[]; onChange: (value: string[]) => void }) {
  const [typed, setTyped] = useState(value.join("\n"));
  const text = lines(typed).join("\n") === value.join("\n") ? typed : value.join("\n");
  return <Field {...field} lines={4} value={text} onChange={(next) => { setTyped(next); onChange(lines(next)); }} />;
}

/** A form from a JSON Schema: text, numbers, yes/no, choices and lists of text. `missing` names
 * the choices that are needed and have none. */
export function SchemaForm({ id, schema, values, onChange, missing = [] }: {
  id: string; schema: Schema; values: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; missing?: string[];
}) {
  const t = useT();
  const fields = Object.entries(schema.properties ?? {});
  const required = new Set(schema.required ?? []);
  if (fields.length === 0) return <Text id={`${id}/none`} name={t("This action needs no input.")} quiet><p className="small">{t("This action needs no input.")}</p></Text>;
  const set = (key: string, value: unknown) => {
    const next = { ...values };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(next);
  };
  return (
    <div className="stack">
      {fields.map(([key, s]) => {
        const name = `${s.title ?? key}${required.has(key) ? " *" : ""}`;
        const help = s.description ? <span className="help">{s.description}</span> : undefined;
        const value = values[key];
        const own = { id: `${id}/${key}`, name, help: s.description };
        if (!editable(s)) {
          return (
            <Text key={key} id={own.id} name={name}>
              <div className="lbl">{name}{help}
                <pre className="cmdout" data-testid="panel-readonly">{value === undefined ? "–" : JSON.stringify(value, null, 2)}</pre>
                <span className="help">{t("This field cannot be changed here.")}</span>
              </div>
            </Text>
          );
        }
        const [kind] = kinds(s).filter((k) => k !== "null");
        if (s.enum) {
          return (
            <Choice key={key} {...own} field={key} value={value === undefined ? "" : String(value)} missing={missing.includes(key) && t("Choose")}
              options={[{ value: "", name: "–" }, ...s.enum.map((x) => ({ value: String(x), name: String(x) }))]}
              onChange={(next) => set(key, next === "" ? undefined : s.enum!.find((x) => String(x) === next))} />
          );
        }
        if (kind === "boolean") {
          return (
            <Switch key={key} id={own.id} name={name} field={key} on={value === true} onChange={(on) => set(key, on)}>
              {name}{help}
            </Switch>
          );
        }
        if (kind === "number" || kind === "integer") {
          return (
            <Field key={key} {...own} field={key} type="number" min={s.minimum} max={s.maximum} step={kind === "integer" ? 1 : "any"} required={required.has(key)}
              value={typeof value === "number" ? String(value) : ""}
              onChange={(next) => set(key, next === "" ? undefined : kind === "integer" ? Math.trunc(Number(next)) : Number(next))} />
          );
        }
        if (kind === "array") {
          return (
            <Lines key={key} {...own} field={key} help={<>{s.description && <>{s.description} </>}{t("One per line.")}</>}
              value={Array.isArray(value) ? value.map(String) : []} onChange={(next) => set(key, next)} />
          );
        }
        const secret = s.format === "password" || s.writeOnly === true;
        return (
          <Field key={key} {...own} field={key} type={secret ? "password" : "text"} autoComplete={secret ? "new-password" : "off"}
            maxLength={s.maxLength} required={required.has(key)} value={typeof value === "string" ? value : ""}
            onChange={(next) => set(key, next === "" ? undefined : next)} />
        );
      })}
    </div>
  );
}

export function FormSection({ workload, id, title, section, info, start, shown, onSettled }: Turn & {
  workload: string; id: string; title: string; section: Extract<Said, { type: "form" }>; info: ActionInfo | undefined; start: Start;
}) {
  const t = useT();
  const may = useMay();
  const agreed = useAgreed();
  const { data, error } = useSource<Record<string, unknown>>(workload, section.source);
  const [edited, setEdited] = useState<Record<string, unknown> | null>(null);
  const [missing, setMissing] = useState<string[]>([]);
  const current = data && typeof data.data === "object" && data.data !== null && !Array.isArray(data.data) ? data.data : null;
  const values = edited ?? current ?? {};
  const allowed = may(info);
  const schema = info?.input ?? {};
  const name = section.title || info?.label || title;
  const save = async (): Promise<ActionResult> => {
    const empty = (schema.required ?? []).filter((key) => schema.properties?.[key]?.enum && values[key] === undefined);
    setMissing(empty);
    if (empty.length) return { ok: false, reason: t("Choose") };
    return start(() => api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/panel/actions/${encodeURIComponent(section.submit)}`, { input: values }));
  };
  useSettled(!section.source || data !== null || error !== null, onSettled);
  if (!shown) return null;
  return (
    <Section id={`panel/${id}`} name={name} title={section.title || info?.label || ""}>
      {error ? <Problem id={`panel/${id}`} text={error} /> : section.source && !data ? <Loading /> : section.source && !current ? <Problem id={`panel/${id}`} text={agreed} /> : (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <fieldset className="bare stack" disabled={!allowed}>
            <SchemaForm id={`panel/${id}/fields`} schema={schema} values={values} onChange={setEdited} missing={missing.filter((key) => values[key] === undefined)} />
          </fieldset>
          {allowed && (
            <div className="row bare">
              <Button id={`panel/${id}/save`} name={t("Prepare the change")} look="primary" submit effect="change" onPress={save} />
              {edited && <Button id={`panel/${id}/undo`} name={t("Undo")} effect="draft" onPress={() => { setEdited(null); setMissing([]); }} />}
            </div>
          )}
        </form>
      )}
    </Section>
  );
}
