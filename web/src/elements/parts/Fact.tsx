// One thing the page knows: a name and a value. `Facts` holds a list of them.
import type { ReactNode } from "react";
import { Sketch } from "../../look/Sketch";
import type { AnySpec, ElementState } from "../types";
import { useElement } from "../useElement";
import type { Data, Named } from "./named";
import "./fact.css";

export const Facts = ({ children }: { children: ReactNode }) => <dl className="facts-list">{children}</dl>;

type Props = Named & Data & {
  /** The value as text, for the index. */
  value?: string;
  state?: ElementState;
  /** How the value is shown; as its text unless given. */
  children?: ReactNode;
};

export function Fact({ id, name, value, state, children = value, ...data }: Props) {
  const el = useElement(id === null ? null : { id, kind: "fact", name, value, state }, { shape: "row" });
  return <div {...data} {...el} className="fact"><Sketch shape="row" /><dt>{name}</dt><dd>{children}</dd></div>;
}

/** One number that says it all, in a box of its own. With `onOpen` it leads to more. */
export function BigFact({ id, name, value, state, hint, onOpen, children = value, ...data }: Props & { hint?: ReactNode; onOpen?: () => void }) {
  const open = async () => { onOpen?.(); return { ok: true } as const; };
  const spec: AnySpec | null = id === null ? null
    : onOpen ? { id, kind: "link", name, value, state, share: "value", actions: [{ name: "open", effect: "look", run: open }] }
    : { id, kind: "fact", name, value, state };
  const link = onOpen && { role: "link", tabIndex: 0, onClick: onOpen, onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter") onOpen(); } };
  return (
    <div {...data} {...useElement(spec)} {...link} className="card kpi">
      <Sketch shape="box" />
      <span className="label">{name}</span>
      <span className="value">{children}</span>
      {hint && <span className="hint">{hint}</span>}
    </div>
  );
}

/** How full something is. */
export function Meter({ id, name, value, max }: Named & { value: number | null | undefined; max: number }) {
  const known = value !== null && value !== undefined && max > 0;
  const ratio = known ? Math.min(1, value / max) : 0;
  const tone = ratio > 0.9 ? "bad" : ratio > 0.75 ? "warn" : "";
  const state = !known ? "empty" : tone === "bad" ? "problem" : tone === "warn" ? "warning" : "ok";
  const el = useElement(id === null ? null : { id, kind: "fact", name, value: known ? `${Math.round(ratio * 100)} %` : undefined, state }, { shape: "pill" });
  if (!known) return <div {...el} className="meter" />;
  return (
    <div {...el} className={`meter ${tone}`} role="meter" aria-valuemin={0} aria-valuemax={max} aria-valuenow={value} aria-label={name}>
      <span style={{ width: `${ratio * 100}%` }} />
    </div>
  );
}
