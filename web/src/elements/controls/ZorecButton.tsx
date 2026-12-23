// Zorec himself as a button: the figure at the lower right that opens his window.
import type { ReactNode } from "react";
import { useElement } from "../useElement";

type Props = { id: string; /** Says his mood too. */ name: string; title: string; mood: string; onPress: () => void; children: ReactNode };

export function ZorecButton({ id, name, title, mood, onPress, children }: Props) {
  const run = async () => { onPress(); return { ok: true } as const; };
  const el = useElement({ id, kind: "button", name, actions: [{ name: "press", effect: "look", run }] });
  return <button {...el} type="button" className="zorec-fab" data-mood={mood} aria-label={name} title={title} onClick={onPress}>{children}</button>;
}
