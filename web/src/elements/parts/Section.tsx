// A part of a page with a heading: the box things stand in.
import type { ReactNode } from "react";
import { Sketch } from "../../look/Sketch";
import type { ElementState } from "../types";
import { useElement } from "../useElement";
import { Within, type Data, type Named } from "./named";
import "./section.css";

type Props = Named & Data & {
  /** What stands in the heading; the name unless given. */
  title?: ReactNode;
  sub?: ReactNode;
  /** What stands beside the heading. */
  action?: ReactNode;
  state?: ElementState;
  /** The content reaches the outline: a table, a list. */
  flush?: boolean;
  children: ReactNode;
};

export function Section({ id, name, title = name, sub, action, state, flush = false, children, ...data }: Props) {
  const el = useElement(id === null ? null : { id, kind: "section", name, state });
  return (
    <section {...data} {...el} className="card">
      <Sketch shape="box" />
      <Within of={id}>
        {title && (
          <header>
            <div>
              <h2>{title}</h2>
              {sub && <div className="sub">{sub}</div>}
            </div>
            {action}
          </header>
        )}
        <div className={flush ? "body flush" : "body"}>{children}</div>
      </Within>
    </section>
  );
}
