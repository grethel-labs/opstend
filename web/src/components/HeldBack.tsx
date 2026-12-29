import { useT } from "../lib";
import { Note } from "./Note";

/** Where old backups are not cleared away because a check does not pass. It stays until one does. */
export type Held = { title: string; detail: string; reason: string; since: string };

export function HeldBack({ id, held }: { id: string; held?: Held[] }) {
  const t = useT();
  return (
    <>
      {(held ?? []).map((h, i) => (
        <Note key={h.title} id={`${id}/${i}`}>
          {[`${h.title}. ${h.detail}`, h.reason && t("The check said: {reason}", { reason: h.reason })].filter(Boolean).join(" ")}
        </Note>
      ))}
    </>
  );
}
