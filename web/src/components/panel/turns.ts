// Whose turn it is to be drawn: the sections of a panel appear from the top down, each once
// those above have their data, so that nothing under a finger moves (#928).
import type { Section } from "./types";

/** The sections that ask the service for something before they can be drawn. */
const WAITS = ["facts", "table", "form"];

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

/** Which sections are drawn now, and whether none of them holds back another. `settled` are
 * those that had their turn; what was drawn once (`before`) stays. */
export function turnsOf(sections: readonly Section[], settled: ReadonlySet<string>, before: ReadonlySet<string>) {
  const marks = marksOf(sections);
  let above = true;
  const turns = sections.map((section, place) => {
    const mark = marks[place];
    const turn = { mark, shown: above || before.has(mark) };
    above = above && (!WAITS.includes(section.type) || settled.has(mark));
    return turn;
  });
  return { turns, all: above };
}
