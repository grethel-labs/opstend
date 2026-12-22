// Words that Zorec and code can point at: a sentence, a note, an answer.
import type { ReactNode } from "react";
import { useElement } from "../useElement";
import { Within, type Data, type Named } from "./named";

type Props = Named & Data & {
  /** The text for the index; what stands inside when that is plain text. */
  value?: string;
  quiet?: boolean;
  children: ReactNode;
};

export function Text({ id, name, value, quiet = false, children, ...data }: Props) {
  const text = value ?? (typeof children === "string" ? children : undefined);
  const el = useElement(id === null ? null : { id, kind: "text", name, value: text });
  return <div {...data} {...el} className={quiet ? "text muted" : "text"}><Within of={id}>{children}</Within></div>;
}
