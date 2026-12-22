// What every drawing is: one picture with a sentence that says the same. When something in it
// leads somewhere it is a group with that sentence, so its links stay reachable.
import type { ReactNode } from "react";
import { Link } from "../../elements/controls/Link";
import { State, type Tone } from "../../elements/parts/State";
import { Sketch } from "../Sketch";
import "./drawings.css";

/** One thing in a drawing: a machine, an application, a step on a way. */
export interface Thing {
  key: string;
  name: string;
  note?: string;
  /** The state as a word; the tone gives it its sign and colour. */
  state?: { tone: Tone; word: string };
  /** Where it leads; `id` is the id of that link on the page. */
  to?: { id: string; path: string };
}

export function Drawing({ kind, label, things = [], children }: { kind: string; label: string; things?: readonly Thing[]; children: ReactNode }) {
  return (
    <div className={`drawing ${kind}`} role={things.some((thing) => thing.to) ? "group" : "img"} aria-label={label}>
      {children}
    </div>
  );
}

/** A thing in its box. */
export const Box = ({ thing }: { thing: Thing }) => (
  <div className="drawn-box">
    <Sketch shape="box" />
    <Words thing={thing} />
  </div>
);

export const Words = ({ thing: { name, note, state, to } }: { thing: Thing }) => (
  <>
    {to ? <Link id={to.id} name={name} to={to.path} /> : <b>{name}</b>}
    {note && <span className="drawn-note">{note}</span>}
    {state && <State tone={state.tone}>{state.word}</State>}
  </>
);
