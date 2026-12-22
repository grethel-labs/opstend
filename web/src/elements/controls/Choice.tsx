// One of several: a menu, chips beside each other, or a list with a sentence for each.
import { useId, type ReactNode } from "react";
import { Sketch } from "../../look/Sketch";
import type { Data } from "../parts/named";
import type { ActionResult, ControlSpec, Effect } from "../types";
import { useElement } from "../useElement";
import { t } from "../words";
import { useFormMarks, type FormState } from "./formMarks";
import { SelectBox, type Option } from "./native";
import "./choice.css";

export type { Option } from "./native";

type Props = Data & FormState & {
  id: string;
  name: string;
  options: readonly Option[];
  value: string;
  onChange: (value: string) => void;
  look?: "menu" | "chips" | "list";
  /** `draft` on a form, `look` for a filter or a view. */
  effect?: Exclude<Effect, "change">;
  help?: ReactNode;
  labelHidden?: boolean;
  disabled?: string | false;
  field?: string;
};

/** What `select` was given as one of the options: by its value or by its name. */
export const asOption = (options: readonly Option[], input: unknown) =>
  options.find((o) => !o.disabled && o.value === input) ?? options.find((o) => !o.disabled && o.name === input);

export function Choice({ id, name, options, value, onChange, look = "menu", effect = "draft", help, labelHidden = false, disabled = false, field, edited, missing, problem, ...data }: Props) {
  const own = useId();
  const select = async (input?: unknown): Promise<ActionResult> => {
    const option = asOption(options, input);
    if (!option) return { ok: false, reason: t("That is not one of the choices.") };
    onChange(option.value);
    return { ok: true };
  };
  const chosen = options.find((o) => o.value === value);
  const spec: ControlSpec = {
    id, name, kind: "choice", value: chosen?.name ?? value, share: "value", state: disabled ? "off" : chosen ? undefined : "empty", disabled: disabled || undefined,
    actions: [{ name: "select", effect, input: { type: "string", enum: options.filter((o) => !o.disabled).map((o) => o.value) }, run: select }],
  };
  const el = useElement(spec);
  useFormMarks(id, { edited, missing, problem });
  const why = problem || missing;
  const told = [help && `${own}-help`, why && `${own}-why`].filter(Boolean).join(" ") || undefined;
  const label = labelHidden ? "sr-only" : "choice-name";
  const off = Boolean(disabled);
  return (
    <div {...data} className="ask-for">
      {look === "menu" ? <label htmlFor={own} className={labelHidden ? "sr-only" : undefined}>{name}</label> : <span id={own} className={label}>{name}</span>}
      {help && <span id={`${own}-help`} className="help">{help}</span>}
      {look === "menu" && <SelectBox el={el} id={own} name={field} value={value} options={options} onText={onChange} disabled={off} title={disabled || undefined} aria-invalid={problem ? true : undefined} aria-describedby={told} />}
      {look === "chips" && (
        <div {...el} className="chips" role="group" aria-labelledby={own} aria-describedby={told}>
          {options.map((o) => (
            <button key={o.value} type="button" aria-pressed={o.value === value} disabled={off || o.disabled} title={disabled || undefined} data-gives="" onClick={() => onChange(o.value)}>
              <Sketch shape="pill" fill={o.value === value ? "zigzag" : undefined} seed={1 + (o.value.length % 12)} />{o.name}
            </button>
          ))}
        </div>
      )}
      {look === "list" && (
        <div {...el} className="choices" role="radiogroup" aria-labelledby={own} aria-describedby={told}>
          {options.map((o) => (
            <label key={o.value} className={off || o.disabled ? "choice off" : "choice"}>
              <Sketch shape="box" seed={1 + (o.value.length % 12)} />
              <input type="radio" name={field ?? own} value={o.value} checked={o.value === value} disabled={off || o.disabled} onChange={() => onChange(o.value)} />
              <span><b>{o.name}</b>{o.help && <span className="small muted">{o.help}</span>}</span>
            </label>
          ))}
        </div>
      )}
      {why && <span id={`${own}-why`} className={problem ? "field-why bad" : "field-why"}>{why}</span>}
    </div>
  );
}
