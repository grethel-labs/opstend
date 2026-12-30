// Something to press.
import type { ReactNode } from "react";
import { Icon } from "../../components/Icon";
import { Sketch } from "../../look/Sketch";
import type { Data, Named } from "../parts/named";
import type { ActionResult, ActionSpec, ControlSpec } from "../types";
import { useElement } from "../useElement";
import { refuse } from "../why";
import "./button.css";

/** `primary`: the one thing to do here. `danger`: takes something away. `quiet`: no outline. */
export type ButtonLook = "plain" | "primary" | "danger" | "quiet";

/** What pressing does. A change ends at its preview or at an open confirmation, and says so. */
type Press =
  | { effect: "look" | "draft"; onPress: () => unknown }
  | { effect: "change"; onPress: () => Promise<ActionResult> };

export type ButtonProps = Named & Data & Press & Pick<ActionSpec, "by" | "call" | "asks"> & {
  /** What the action is called in the index: "restart". */
  action?: string;
  look?: ButtonLook;
  small?: boolean;
  icon?: string;
  /** Only the icon is seen; the name is read out. */
  iconOnly?: boolean;
  /** It works on what was asked of it. */
  busy?: boolean;
  /** It is one of several, and the one that holds. */
  pressed?: boolean;
  /** Why it cannot be pressed, as a sentence. It can still be reached, and says so when pressed. */
  disabled?: string | false;
  /** It sends the form it stands in; what the form does then is `onPress` too. */
  submit?: boolean;
  /** What stands on it; the name unless given. */
  children?: ReactNode;
};

/** The class of a look; links that look like a button share it. */
export const buttonClass = (look: ButtonLook, small = false) =>
  ["btn", { plain: "", primary: "primary", danger: "danger", quiet: "ghost" }[look], small ? "small" : ""].filter(Boolean).join(" ");

export function Button({ id, name, effect, onPress, by, call, asks, action = "press", look = "plain", small = false, icon, iconOnly = false, busy = false, disabled = false, submit = false, pressed, children = name, ...data }: ButtonProps) {
  const run = async (): Promise<ActionResult> => {
    const result = await onPress();
    return effect === "change" ? (result as ActionResult) : { ok: true };
  };
  const spec: ControlSpec | null = id === null ? null
    : { id, kind: "button", name, state: busy ? "busy" : disabled ? "off" : undefined, disabled: disabled || undefined, actions: [{ name: action, effect, by, call, asks, run }] };
  // While it works there is nothing to say: then it is off for the browser too.
  const why = !busy && disabled ? disabled : undefined;
  return (
    <button {...data} {...useElement(spec)} type={submit ? "submit" : "button"} className={buttonClass(look, small)} data-gives=""
      disabled={busy} aria-disabled={why ? true : undefined} title={disabled || (iconOnly ? name : undefined)} aria-label={iconOnly ? name : undefined} aria-busy={busy || undefined} aria-pressed={pressed}
      onClick={why ? refuse(why) : submit ? undefined : () => void onPress()}>
      {look !== "quiet" && <Sketch shape="box" />}
      {icon && <Icon name={icon} size={small ? 14 : 16} />}
      {!iconOnly && children}
    </button>
  );
}
