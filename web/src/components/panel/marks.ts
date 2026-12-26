// What tells the sections of a panel apart while its page is open.
import type { Section } from "./types";

/** What tells a section apart whatever stands before it: its own id, else what it shows. A
 * second one of the same gets a number. */
export function marksOf(sections: readonly Section[]): string[] {
  const seen = new Map<string, number>();
  return sections.map((s) => {
    const mark = s.id ?? JSON.stringify([
      s.type,
      "source" in s ? s.source : null,
      "submit" in s ? s.submit : null,
      "actions" in s ? s.actions.map((a) => a.action) : null,
      "service" in s ? [s.service, s.port] : null,
    ]);
    const times = (seen.get(mark) ?? 0) + 1;
    seen.set(mark, times);
    return times === 1 ? mark : `${mark}#${times}`;
  });
}
