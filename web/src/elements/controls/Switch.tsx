// Yes or no: a box to tick.
import type { ReactNode } from "react";
import type { Data } from "../parts/named";
import type { ActionResult, ControlSpec, Effect } from "../types";
import { useElement } from "../useElement";
import { t } from "../words";
import { useFormMarks, type FormState } from "./formMarks";
import { TickBox } from "./native";

type Props = Data & FormState & {
  id: string;
  name: string;
  on: boolean;
  onChange: (on: boolean) => void;
  /** `draft` on a form, `look` when it only changes what is shown. */
  effect?: Exclude<Effect, "change">;
  /** Only a person ticks it: a confirmation of their own. */
  by?: "person";
  disabled?: string | false;
  field?: string;
  /** What stands beside the box; the name unless given. */
  children?: ReactNode;
};

/** What `set` was given as yes or no. */
export const asYes = (input: unknown) => (input === true || input === "true" ? true : input === false || input === "false" ? false : null);

export function Switch({ id, name, on, onChange, effect = "draft", by, disabled = false, field, children = name, edited, missing, problem, ...data }: Props) {
  const set = async (input?: unknown): Promise<ActionResult> => {
    const yes = asYes(input);
    if (yes === null) return { ok: false, reason: t("Give yes or no.") };
    onChange(yes);
    return { ok: true };
  };
  const spec: ControlSpec = {
    id, name, kind: "switch", value: String(on), share: "value", state: disabled ? "off" : undefined, disabled: disabled || undefined,
    actions: [{ name: "set", effect, by, input: { type: "boolean" }, run: set }],
  };
  const el = useElement(spec, { shape: "box" });
  useFormMarks(id, { edited, missing, problem });
  return (
    <TickBox el={{ ...data, ...el }} checked={on} onTick={onChange} disabled={Boolean(disabled)} title={disabled || undefined} name={field} aria-label={children === name ? undefined : name}>
      {children}
    </TickBox>
  );
}
