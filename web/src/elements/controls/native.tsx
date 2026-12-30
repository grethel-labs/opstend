// The browser's own controls inside a drawn outline. Field, Choice, Switch and Setting are
// built from them; pages never use them directly.
import type { ComponentProps, ReactNode } from "react";
import { Sketch } from "../../look/Sketch";
import { refuse } from "../why";
import type { ElementProps } from "../useElement";
import "./field.css";

type Element = Partial<ElementProps>;

export type InputProps = Omit<ComponentProps<"input">, "onChange" | "value" | "ref"> & { value: string; onText: (value: string) => void };

/** One line of text, a number, a date; `lines` makes it several lines. */
export function TextBox({ el, lines, mono = false, onText, ...input }: InputProps & { el?: Element; lines?: number; mono?: boolean }) {
  const native = { className: mono ? "field code" : "field", onChange: (e: { target: { value: string } }) => onText(e.target.value) };
  return (
    <span {...el} className="fbox" data-around="">
      <Sketch shape="box" />
      {lines ? <textarea {...(input as ComponentProps<"textarea">)} {...native} rows={lines} /> : <input {...input} {...native} />}
    </span>
  );
}

export interface Option {
  value: string;
  name: string;
  /** One sentence on what choosing it means. */
  help?: ReactNode;
  disabled?: boolean;
}

export function SelectBox({ el, options, onText, ...select }: Omit<ComponentProps<"select">, "onChange" | "ref"> & { el?: Element; options: readonly Option[]; onText: (value: string) => void }) {
  return (
    <span {...el} className="fbox" data-around="">
      <Sketch shape="box" />
      <select {...select} className="field" onChange={(e) => onText(e.target.value)}>
        {options.map((o) => <option key={o.value} value={o.value} disabled={o.disabled}>{o.name}</option>)}
      </select>
    </span>
  );
}

/** A box to tick, with what it means beside it. `why` it is off is said when it is pressed. */
export function TickBox({ el, onTick, why, children, ...input }: Omit<ComponentProps<"input">, "onChange" | "ref" | "type" | "children"> & { el?: Element; onTick: (on: boolean) => void; why?: string; children: ReactNode }) {
  return (
    <label {...el} className="tick" data-around="">
      <input {...input} type="checkbox" title={why} aria-disabled={why ? true : undefined}
        // Refused already with the click; asked once more, should a browser tell of a change all the same.
        onClick={why ? refuse(why) : undefined} onChange={(e) => { if (!why) onTick(e.target.checked); }} />
      <span className="tbox"><Sketch shape="box" /><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 13l5 5L20 6" /></svg></span>
      <span className="tick-words">{children}</span>
    </label>
  );
}
