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
  /** For a choice that holds as soon as a person makes it: what `select` does instead of
   * making it, for whoever is not that person. It opens a confirmation. */
  ask?: (value: string) => Promise<ActionResult>;
  help?: ReactNode;
  labelHidden?: boolean;
  disabled?: string | false;
  field?: string;
};

/** What `select` was given as one of the options: by its value or by its name. */
export const asOption = (options: readonly Option[], input: unknown) =>
  options.find((o) => !o.disabled && o.value === input) ?? options.find((o) => !o.disabled && o.name === input);

export function Choice({ id, name, options, value, onChange, look = "menu", effect = "draft", ask, help, labelHidden = false, disabled = false, field, edited, missing, problem, ...data }: Props) {
  const own = useId();
  const select = async (input?: unknown): Promise<ActionResult> => {
    const option = asOption(options, input);
    if (!option) return { ok: false, reason: t("That is not one of the choices.") };
    if (ask) return ask(option.value);
    onChange(option.value);
    return { ok: true };
  };
  const chosen = options.find((o) => o.value === value);
  const spec: ControlSpec = {
    id, name, kind: "choice", value: chosen?.name ?? value, share: "value", state: disabled ? "off" : chosen ? undefined : "empty", disabled: disabled || undefined,
    actions: [{ name: "select", effect: ask ? "change" : effect, input: { type: "string", enum: options.filter((o) => !o.disabled).map((o) => o.value) }, run: select }],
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
      {look === "chips" && <Chips el={el} options={options} value={value} onChange={onChange} off={off} why={disabled || undefined} aria-labelledby={own} aria-describedby={told} />}
      {look === "list" && <Radios el={el} options={options} value={value} onChange={onChange} off={off} name={field ?? own} aria-labelledby={own} aria-describedby={told} />}
      {why && <span id={`${own}-why`} className={problem ? "field-why bad" : "field-why"}>{why}</span>}
    </div>
  );
}

type Group = Data & {
  el: object;
  options: readonly Option[];
  value: string;
  onChange: (value: string) => void;
  off: boolean;
  "aria-labelledby": string;
  "aria-describedby"?: string;
};

/** The choices beside each other; also the way a setting draws them. */
export function Chips({ el, options, value, onChange, off, why, ...group }: Group & { why?: string }) {
  return (
    <div {...el} {...group} className="chips" role="group">
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} disabled={off || o.disabled} title={why} data-gives="" onClick={() => onChange(o.value)}>
          <Sketch shape="pill" fill={o.value === value ? "zigzag" : undefined} seed={1 + (o.value.length % 12)} />{o.name}
        </button>
      ))}
    </div>
  );
}

/** A list with a sentence for each choice. */
export function Radios({ el, options, value, onChange, off, name, ...group }: Group & { name: string }) {
  return (
    <div {...el} {...group} className="choices" role="radiogroup">
      {options.map((o) => (
        <label key={o.value} className={off || o.disabled ? "choice off" : "choice"}>
          <Sketch shape="box" seed={1 + (o.value.length % 12)} />
          <input type="radio" name={name} value={o.value} checked={o.value === value} disabled={off || o.disabled} onChange={() => onChange(o.value)} />
          <span><b>{o.name}</b>{o.help && <span className="small muted">{o.help}</span>}</span>
        </label>
      ))}
    </div>
  );
}
