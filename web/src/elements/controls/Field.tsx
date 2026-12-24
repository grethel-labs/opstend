// Something to type into: its label, what it is for, the box, and what is wrong with it.
import { useId, type ReactNode } from "react";
import type { Data } from "../parts/named";
import type { ActionResult, ControlSpec } from "../types";
import { useElement } from "../useElement";
import { t } from "../words";
import { useFormMarks, type FormState } from "./formMarks";
import { TextBox, type InputProps } from "./native";

type Props = Data & FormState & Pick<InputProps, "placeholder" | "autoComplete" | "inputMode" | "min" | "max" | "step" | "maxLength" | "pattern" | "required" | "readOnly" | "autoFocus" | "spellCheck" | "onFocus"> & {
  id: string;
  name: string;
  value: string;
  onChange: (value: string) => void;
  type?: "text" | "search" | "number" | "email" | "url" | "tel" | "date" | "time" | "datetime-local" | "password";
  /** A key or token that is not hidden while it is typed: treated like a password all the same. */
  secret?: boolean;
  /** Let the language model read what is typed here (a host name); otherwise it learns only
   * that something is. A password or a secret is never told. */
  share?: "value";
  help?: ReactNode;
  /** Several lines instead of one. */
  lines?: number;
  mono?: boolean;
  /** The label is only read out: a search field that says itself what it is. */
  labelHidden?: boolean;
  disabled?: string | false;
  /** The `name` of the native field in its form. */
  field?: string;
};

/** What `set` was given as the text of a field, or why it does not fit. */
export function asText(input: unknown, type: string | undefined, no: (reason: string) => ActionResult): string | ActionResult {
  if (typeof input !== "string" && typeof input !== "number") return no(t("Give a text."));
  const text = String(input);
  return type === "number" && text !== "" && !Number.isFinite(Number(text)) ? no(t("Give a number.")) : text;
}

export function Field(props: Props) {
  const { id, name, value, onChange, type = "text", secret = false, share, help, lines, mono, labelHidden = false, disabled = false, field, edited, missing, problem, ...rest } = props;
  const own = useId();
  const hidden = secret || type === "password";
  const set = async (input?: unknown): Promise<ActionResult> => {
    const text = asText(input, type, (reason) => ({ ok: false, reason }));
    if (typeof text !== "string") return text;
    onChange(text);
    return { ok: true };
  };
  const spec: ControlSpec = {
    id, name, kind: hidden ? (type === "password" ? "password" : "secret") : "field",
    state: disabled ? "off" : value === "" ? "empty" : undefined, disabled: disabled || undefined,
    value: hidden ? undefined : value,
    share: hidden ? "none" : share ?? (type === "number" || type === "date" || type === "time" || type === "datetime-local" ? "value" : "filled"),
    actions: rest.readOnly ? [] : [{ name: hidden ? "type-secret" : "set", effect: "draft", by: hidden ? "person" : undefined, input: { type: type === "number" ? "number" : "string" }, run: set }],
  };
  const el = useElement(spec);
  useFormMarks(id, { edited, missing, problem });
  const why = problem || missing;
  const told = [help && `${own}-help`, why && `${own}-why`].filter(Boolean).join(" ");
  const { data, input } = split(rest);
  return (
    <div {...data} className="ask-for">
      <label htmlFor={own} className={labelHidden ? "sr-only" : undefined}>{name}</label>
      {help && <span id={`${own}-help`} className="help">{help}</span>}
      <TextBox {...input} el={el} id={own} name={field} type={type} value={value} onText={onChange} lines={lines} mono={mono}
        disabled={Boolean(disabled)} title={disabled || undefined} aria-invalid={problem ? true : undefined} aria-describedby={told || undefined}
        data-zorec-private={hidden ? "" : undefined} />
      {why && <span id={`${own}-why`} className={problem ? "field-why bad" : "field-why"}>{why}</span>}
    </div>
  );
}

/** Attributes for tests go to the whole field, the rest to the native one. */
function split<T extends object>(rest: T) {
  const entries = Object.entries(rest);
  return {
    data: Object.fromEntries(entries.filter(([key]) => key.startsWith("data-"))),
    input: Object.fromEntries(entries.filter(([key]) => !key.startsWith("data-"))),
  };
}
