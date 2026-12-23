// One value a person can set: what it is, what it does, the value, where it comes from. The
// same for OpsTend and for every application.
import { useId, type ReactNode } from "react";
import { useLang, useT, when } from "../../lib";
import { Inside } from "../Page";
import type { Data } from "../parts/named";
import type { ActionResult, ControlSpec, Schema } from "../types";
import { useElement } from "../useElement";
import { t as text } from "../words";
import { asOption, Chips, Radios } from "./Choice";
import { asText } from "./Field";
import { useFormMarks, type FormState } from "./formMarks";
import { SelectBox, TextBox, TickBox, type Option } from "./native";
import { asYes } from "./Switch";
import "./setting.css";

type Typed =
  | { type: "text" | "number"; value: string; onChange: (value: string) => void; share?: "value"; /** A box for a time of day. */ inputType?: "time" }
  /** One entry a line; with `options`, several of them ticked. */
  | { type: "list"; value: readonly string[]; onChange: (value: string[]) => void; share?: "value"; options?: readonly Option[] }
  | { type: "yes-no"; value: boolean; onChange: (value: boolean) => void }
  /** `look` as of a `Choice`: a menu, chips beside each other, or a list with a sentence for each. */
  | { type: "choice"; value: string; options: readonly Option[]; onChange: (value: string) => void; look?: "menu" | "chips" | "list" }
  /** Zorec sees that it exists, its name and when it was changed, never the value; only a
   * person sets it, through the button given as `children`. While a new value is being typed
   * (`typed`) the box for it stands here; what is typed never reaches the page. */
  | { type: "secret"; /** Left out when the page does not know it: nothing is then said to be empty. */ set?: boolean; changedAt?: string | null; typed?: string; onTyped?: (value: string) => void }
  /** A value that is only read here: no box, nothing to set. */
  | { type: "read"; value: string };

type Props = Data & FormState & Typed & {
  id: string;
  name: string;
  help?: ReactNode;
  /** Where the value comes from and where it goes. */
  origin?: ReactNode;
  /** Why it cannot be changed here. */
  disabled?: string | false;
  /** Said instead of the plain sentence of `disabled`, with a sign. */
  lockNote?: ReactNode;
  className?: string;
  field?: string;
  /** `data-` attributes for the browser's own control, not for the whole setting. */
  fieldData?: Data;
  /** What else stands with the value: "Change" for a secret, "Back to the default". */
  children?: ReactNode;
};

const no = (reason: string): ActionResult => ({ ok: false, reason });
/** What is ticked, in the order of the choices and each once. */
const inOrder = (options: readonly Option[], ticked: readonly string[]) => options.map((o) => o.value).filter((v) => ticked.includes(v));
const lines = (value: string) => value.split("\n").map((line) => line.trim()).filter(Boolean);

/** How `set` takes a value of each type: what it accepts, and what it does with it. */
function setting(p: Exclude<Typed, { type: "read" }>): { value?: string; share: ControlSpec["share"]; input: Schema; set: (input: unknown) => ActionResult } {
  const done = (work: () => void): ActionResult => { work(); return { ok: true }; };
  switch (p.type) {
    case "yes-no": return { value: String(p.value), share: "value", input: { type: "boolean" }, set: (input) => {
      const yes = asYes(input);
      return yes === null ? no(text("Give yes or no.")) : done(() => p.onChange(yes));
    } };
    case "choice": return { value: p.options.find((o) => o.value === p.value)?.name ?? p.value, share: "value", input: { type: "string", enum: p.options.map((o) => o.value) }, set: (input) => {
      const option = asOption(p.options, input);
      return option ? done(() => p.onChange(option.value)) : no(text("That is not one of the choices."));
    } };
    case "list": {
      const options = p.options;
      return { value: options ? options.filter((o) => p.value.includes(o.value)).map((o) => o.name).join(", ") : p.value.join(", "), share: p.share ?? (options ? "value" : "filled"), input: { type: "array", items: { type: "string", enum: options?.map((o) => o.value) } }, set: (input) => {
        if (!Array.isArray(input) || !input.every((entry) => typeof entry === "string")) return no(text("Give a list of texts."));
        const given = options && input.map((entry) => asOption(options, entry)?.value);
        if (given?.includes(undefined)) return no(text("That is not one of the choices."));
        return done(() => p.onChange(options ? inOrder(options, given as string[]) : input));
      } };
    }
    case "secret": return { share: "none", input: { type: "string" }, set: () => no(text("Only you can see, type or hand out a secret.")) };
    default: return { value: p.value, share: p.type === "number" ? "value" : p.share ?? "filled", input: { type: p.type === "number" ? "number" : "string" }, set: (input) => {
      const given = asText(input, p.type, no);
      return typeof given === "string" ? done(() => p.onChange(given)) : given;
    } };
  }
}

export function Setting(props: Props) {
  const { id, name, help, origin, disabled = false, lockNote, className, field, fieldData, edited, missing, problem, children } = props;
  const own = useId();
  const secret = props.type === "secret";
  const read = props.type === "read";
  const did = read ? null : setting(props);
  const value = props.type === "read" ? props.value : did!.value;
  // Chips, a list and ticks are several controls: the name is the group's, not one box's.
  const several = (props.type === "choice" && (props.look === "chips" || props.look === "list")) || (props.type === "list" && Boolean(props.options));
  const empty = secret ? props.set === false : value === "";
  const spec: ControlSpec = {
    id, name, kind: secret ? "secret" : "setting", value, share: did?.share ?? "value", state: disabled || read ? "off" : empty ? "empty" : undefined, disabled: disabled || undefined,
    actions: !did ? [] : [secret ? { name: "type-secret", effect: "draft", by: "person", run: async () => did.set(undefined) } : { name: "set", effect: "draft", input: did.input, run: async (given) => did.set(given) }],
  };
  const el = useElement(spec, { shape: "row" });
  useFormMarks(id, { edited, missing, problem });
  const why = problem || missing;
  const told = [help && `${own}-help`, why && `${own}-why`].filter(Boolean).join(" ") || undefined;
  const data = Object.fromEntries(Object.entries(props).filter(([key]) => key.startsWith("data-")));
  return (
    <div {...data} {...el} data-around="" className={className ? `setting ${className}` : "setting"}>
      <div className="setting-name">
        {secret || read || several ? <b id={`${own}-name`}>{name}</b> : <label id={`${own}-name`} htmlFor={own}>{name}</label>}
        {help && <span id={`${own}-help`} className="help">{help}</span>}
        {lockNote ?? (disabled && <span className="help">{disabled}</span>)}
      </div>
      <div className="setting-value">
        <Inside of={id}>
          <Control p={props} common={{ ...fieldData, id: own, name: field, disabled: Boolean(disabled), "aria-invalid": problem ? true : undefined, "aria-describedby": told }} />
          {why && <span id={`${own}-why`} className={problem ? "field-why bad" : "field-why"}>{why}</span>}
          {children && <div className="setting-more">{children}</div>}
          {origin && <div className="help">{origin}</div>}
        </Inside>
      </div>
    </div>
  );
}

type Common = Data & { id: string; name?: string; disabled: boolean; "aria-invalid"?: true; "aria-describedby"?: string };

function Control({ p, common }: { p: Props; common: Common }) {
  const t = useT();
  switch (p.type) {
    case "yes-no": return <TickBox {...common} aria-labelledby={`${common.id}-name`} checked={p.value} onTick={p.onChange}>{p.value ? t("on") : t("off")}</TickBox>;
    case "choice": {
      const group = { el: {}, options: p.options, value: p.value, onChange: p.onChange, off: common.disabled, "aria-labelledby": `${common.id}-name`, "aria-describedby": common["aria-describedby"] };
      if (p.look === "chips") return <Chips {...group} />;
      return p.look === "list" ? <Radios {...group} name={common.name ?? common.id} /> : <SelectBox {...common} value={p.value} options={p.options} onText={p.onChange} />;
    }
    case "list": if (p.options) {
      const tick = (value: string, on: boolean) => p.onChange(inOrder(p.options!, on ? [...p.value, value] : p.value.filter((v) => v !== value)));
      return (
        <div className="row" role="group" aria-labelledby={`${common.id}-name`} aria-describedby={common["aria-describedby"]}>
          {p.options.map((o) => <TickBox key={o.value} name={common.name} disabled={common.disabled || o.disabled} checked={p.value.includes(o.value)} onTick={(on) => tick(o.value, on)}>{o.name}</TickBox>)}
        </div>
      );
    }
    return <TextBox {...common} lines={Math.max(3, p.value.length + 1)} value={p.value.join("\n")} onText={(value) => p.onChange(lines(value))} />;
    case "secret": return p.typed !== undefined && p.onTyped
      ? <TextBox {...common} type="password" autoComplete="new-password" aria-label={p.name} value={p.typed} onText={p.onTyped} data-zorec-private="" />
      : <Secret id={p.id} set={p.set} changedAt={p.changedAt} />;
    case "read": return p.value === "" ? null : <span className="cfg-value">{p.value}</span>;
    default: return <TextBox {...common} type={p.inputType ?? p.type} value={p.value} onText={p.onChange} />;
  }
}

/** Dots for the value, and when it was changed as a fact of its own. */
function Secret({ id, set, changedAt }: { id: string; set?: boolean; changedAt?: string | null }) {
  const t = useT();
  const at = when(changedAt, useLang());
  const el = useElement(changedAt ? { id: `${id}/changed`, kind: "fact", name: t("Changed"), value: at, share: "value" } : null);
  if (set === undefined) return null;
  if (!set) return <span className="muted">{t("not set")}</span>;
  return <span><span className="secret-dots" role="img" aria-label={t("hidden")}>••••••••</span>{changedAt && <span {...el} className="muted small"> · {t("changed {when}", { when: at })}</span>}</span>;
}
