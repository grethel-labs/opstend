// Unit tests of the order in which the sections of a panel appear (src/components/panel/turns.ts).
// A panel is read once when its page opens, so a section that comes later is tested here.
import { expect, test } from "@playwright/test";
import { marksOf, turnsOf } from "../src/components/panel/turns";
import type { Section } from "../src/components/panel/types";

const facts: Section = { type: "facts", source: "state", items: [] };
const table: Section = { type: "table", source: "topics", key: "topic", columns: [], row_actions: [] };
const actions: Section = { type: "actions", actions: [{ action: "add", label: "Add", args: {} }] };
const fresh: Section = { type: "facts", source: "news", items: [] };
const shown = (sections: Section[], settled: string[], before: string[] = []) =>
  turnsOf(sections, new Set(settled), new Set(before)).turns.map((t) => t.shown);

test("a section waits for those above it, whichever answers first", () => {
  const [first, second] = marksOf([facts, table, actions]);
  expect(shown([facts, table, actions], [])).toEqual([true, false, false]);
  expect(shown([facts, table, actions], [second])).toEqual([true, false, false]);
  expect(shown([facts, table, actions], [first])).toEqual([true, true, false]);
  expect(turnsOf([facts, table, actions], new Set([first, second]), new Set()).all).toBe(true);
});

test("a section added at the top takes away nothing that was drawn, and is not taken for another", () => {
  const before = marksOf([facts, table, actions]);
  const after = [fresh, facts, table, actions];
  expect(marksOf(after).slice(1)).toEqual(before);
  expect(shown(after, before, before)).toEqual([true, true, true, true]);
  expect(turnsOf(after, new Set(before), new Set(before)).all).toBe(false);
});

test("two sections that show the same are told apart", () => {
  expect(new Set(marksOf([facts, facts])).size).toBe(2);
});
