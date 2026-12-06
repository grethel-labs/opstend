// Unit tests of how release notes written by others are read (src/components/releaseText.ts):
// a small part of Markdown becomes structure, HTML and addresses other than https never do.
import { expect, test } from "@playwright/test";
import { blocks, inline, safeHref, type Block, type Line } from "../src/components/releaseText";

const lines = (...texts: string[]): Line[] => texts.map((text) => ({ text, marks: [] }));
const links = (all: Block[]) =>
  all.flatMap((b) => (b.kind === "list" ? b.items : b.kind === "quote" ? b.lines : b.kind === "blank" ? [] : [b]))
    .flatMap((p) => p.inline)
    .filter((i) => i.kind === "link");

test("headings, list items, quotes and alerts become blocks", () => {
  const out = blocks(lines("### 🐞 Bug Fixes", "- one", "* two", "  - nested", "", "> [!WARNING]", "> Read this first.", "> second line", "plain"));
  expect(out.map((b) => b.kind)).toEqual(["heading", "list", "blank", "quote", "text"]);
  expect(out[0]).toMatchObject({ kind: "heading", inline: [{ kind: "text", text: "🐞 Bug Fixes" }] });
  expect(out[1]).toMatchObject({ kind: "list", items: [{ depth: 0, inline: [{ text: "one" }] }, { depth: 0, inline: [{ text: "two" }] }, { depth: 1, inline: [{ text: "nested" }] }] });
  expect(out[3]).toMatchObject({ kind: "quote", alert: "warning", lines: [{ inline: [{ text: "Read this first." }] }, { inline: [{ text: "second line" }] }] });
  expect(blocks(lines("> just a quote"))).toMatchObject([{ kind: "quote", alert: null, lines: [{ inline: [{ text: "just a quote" }] }] }]);
  // An alert of an unknown kind stays a plain quote line; an issue number is no heading.
  expect(blocks(lines("> [!DANGER]"))).toMatchObject([{ kind: "quote", alert: null, lines: [{ inline: [{ text: "[!DANGER]" }] }] }]);
  expect(blocks(lines("#123 fixed"))).toMatchObject([{ kind: "text", inline: [{ text: "#123 fixed" }] }]);
});

test("the marks of a line stay with the block it becomes", () => {
  const out = blocks([
    { text: "### Breaking changes", marks: ["breaking"] },
    { text: "- Node.js 18 is no longer supported.", marks: ["breaking"] },
    { text: "> Back up first, the data is migrated.", marks: ["migration"] },
  ]);
  expect(out).toMatchObject([
    { kind: "heading", marks: ["breaking"] },
    { kind: "list", items: [{ marks: ["breaking"] }] },
    { kind: "quote", lines: [{ marks: ["migration"] }] },
  ]);
});

test("code spans and https links are found; the punctuation of a sentence is not part of an address", () => {
  expect(inline("Run `opstend demo` and see [the docs](https://example.org/a?b=1#c) or https://example.org/x.")).toEqual([
    { kind: "text", text: "Run " },
    { kind: "code", text: "opstend demo" },
    { kind: "text", text: " and see " },
    { kind: "link", text: "the docs", href: "https://example.org/a?b=1#c", host: "example.org" },
    { kind: "text", text: " or " },
    { kind: "link", text: "https://example.org/x", href: "https://example.org/x", host: "example.org" },
    { kind: "text", text: "." },
  ]);
});

test("HTML in a release text stays text", () => {
  for (const hostile of ['<script>alert(1)</script>', '<img src=x onerror="alert(1)">', "<b>bold</b>", "&lt;i&gt;", "<style>body{display:none}</style>"]) {
    expect(inline(hostile), hostile).toEqual([{ kind: "text", text: hostile }]);
    expect(blocks(lines(hostile)), hostile).toEqual([{ kind: "text", marks: [], inline: [{ kind: "text", text: hostile }] }]);
  }
  // An HTML link stays text around it; only its https address is found, as a bare address.
  expect(inline('<a href="https://example.org">x</a>')).toEqual([
    { kind: "text", text: '<a href="' },
    { kind: "link", text: "https://example.org", href: "https://example.org/", host: "example.org" },
    { kind: "text", text: '">x</a>' },
  ]);
});

test("only https addresses become links", () => {
  for (const hostile of [
    "[click](javascript:alert(1))",
    "[click](javascript:alert`1`)",
    "[click](JaVaScRiPt:alert(1))",
    "[click](data:text/html;base64,PHNjcmlwdD4=)",
    "[click](http://example.org)",
    "[click](//example.org)",
    "[click](https://user:secret@example.org)",
    "javascript:alert(1)",
    "http://example.org",
    "see [x](vbscript:msgbox) and <javascript:alert(1)>",
  ]) {
    expect(links(blocks(lines(hostile, `- ${hostile}`, `> ${hostile}`, `### ${hostile}`))), hostile).toEqual([]);
  }
  expect(safeHref("javascript:alert(1)")).toBeNull();
  expect(safeHref(" https://example.org/a ")).toBe("https://example.org/a");
  // Text that only looks like an address keeps its own text, and the address is the real one.
  const [link] = links(blocks(lines("[https://example.org](https://evil.example/)")));
  expect(link).toMatchObject({ text: "https://example.org", href: "https://evil.example/", host: "evil.example" });
});

test("long text is read in linear time", () => {
  const start = Date.now();
  blocks(lines("`".repeat(50_000), "[".repeat(50_000), "https://" + ".".repeat(50_000), "#".repeat(50_000) + "x", ">".repeat(50_000)));
  expect(Date.now() - start).toBeLessThan(2000);
});
