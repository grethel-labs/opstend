// Unit tests of what tells the sections of a panel apart (src/components/panel/marks.ts). The
// order in which they appear is that of every page (turns.spec.ts).
import { expect, test } from "@playwright/test";
import { marksOf } from "../src/components/panel/marks";
import type { Section } from "../src/components/panel/types";

const facts: Section = { type: "facts", source: "state", items: [] };
const table: Section = { type: "table", source: "topics", key: "topic", columns: [], row_actions: [] };
const fresh: Section = { type: "facts", source: "news", items: [] };

test("a section added at the top is not taken for another", () => {
  expect(marksOf([fresh, facts, table]).slice(1)).toEqual(marksOf([facts, table]));
});

test("two sections that show the same are told apart", () => {
  expect(new Set(marksOf([facts, facts])).size).toBe(2);
});
