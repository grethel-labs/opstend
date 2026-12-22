// One thing in a list.
import type { ReactNode } from "react";
import { Sketch } from "../../look/Sketch";
import { Inside } from "../Page";
import type { ElementState } from "../types";
import { useElement } from "../useElement";
import type { Data } from "./named";
import "./list.css";

type Props = Data & { id: string; name: string; state?: ElementState; children: ReactNode };

export function Row({ id, name, state, children, ...data }: Props) {
  const el = useElement({ id, kind: "row", name, state });
  return <li {...data} {...el} className="line"><Sketch shape="row" /><Inside of={id}>{children}</Inside></li>;
}
