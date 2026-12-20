// Unit tests of how the shop page sorts programs: sections, search, filters and counts.
import { expect, test } from "@playwright/test";
import { categories, capitalise, counts, filterPrograms, isInstalled, repeatsTitle, sections, withUpdate } from "../src/shop/filter";
import type { Instance, Program } from "../src/shop/types";

const inst = (over: Partial<Instance> = {}): Instance => ({
  workload: "w", name: "w", variant: null, version: "1.0.0", host_name: "h", environment: "production", state: "running",
  role: "app", expires_at: null, checks_passed: null, policy: "ask", update: null, ...over,
});
const prog = (id: string, over: Partial<Program> = {}): Program => ({
  id, name: id, description: `${id} description`, category: "Media", publisher: null, origin: "builtin", repository: null,
  version: "1.0.0", status: "approved", mark: null, system: false, variants: [], instances: [], waiting: null, problems: [], found: null, ...over,
});
const update = { state: "available", version: "2", kind: "minor", text: "", step: null, steps: null, scheduled_for: null, job: null, review: null } as const;

const jelly = prog("jellyfin", { name: "Jellyfin", category: "Media", instances: [inst({ update })] });
const vault = prog("vaultwarden", { name: "Vaultwarden", category: "Security", description: "Password manager", instances: [inst()] });
const box = prog("sandboxed", { name: "Sandboxed", category: "Tools", instances: [inst({ environment: "sandbox" })] });
const free = prog("whoami", { name: "Whoami", category: "Tools", publisher: "grethel-labs" });
const all = [jelly, vault, box, free];

test("a program is installed when any instance exists, sandboxes included", () => {
  expect(all.map(isInstalled)).toEqual([true, true, true, false]);
  expect(withUpdate(jelly)).toBe(true);
  expect(withUpdate(vault)).toBe(false);
});

test("sections split installed from not installed, keeping the server's order", () => {
  const s = sections(all);
  expect(s.installed.map((p) => p.id)).toEqual(["jellyfin", "vaultwarden", "sandboxed"]);
  expect(s.available.map((p) => p.id)).toEqual(["whoami"]);
});

test("search matches name, description, publisher and category, ignoring case and accents", () => {
  expect(filterPrograms(all, { q: "PASSWORD", seg: "all", cat: "all" }).map((p) => p.id)).toEqual(["vaultwarden"]);
  expect(filterPrograms(all, { q: "grethel", seg: "all", cat: "all" }).map((p) => p.id)).toEqual(["whoami"]);
  expect(filterPrograms(all, { q: "  media ", seg: "all", cat: "all" }).map((p) => p.id)).toEqual(["jellyfin"]);
  expect(filterPrograms([prog("x", { name: "Caf\u00e9" })], { q: "cafe", seg: "all", cat: "all" })).toHaveLength(1);
  expect(filterPrograms(all, { q: "nothing at all", seg: "all", cat: "all" })).toEqual([]);
});

test("filters and category combine; counts ignore the segment but follow search and category", () => {
  expect(filterPrograms(all, { q: "", seg: "updates", cat: "all" }).map((p) => p.id)).toEqual(["jellyfin"]);
  expect(filterPrograms(all, { q: "", seg: "available", cat: "Tools" }).map((p) => p.id)).toEqual(["whoami"]);
  expect(filterPrograms(all, { q: "", seg: "sandboxes", cat: "all" }).map((p) => p.id)).toEqual(["sandboxed"]);
  expect(counts(all, { q: "", cat: "all" })).toEqual({ all: 4, installed: 3, available: 1, updates: 1, sandboxes: 1 });
  expect(counts(all, { q: "", cat: "Tools" })).toEqual({ all: 2, installed: 1, available: 1, updates: 0, sandboxes: 1 });
});

test("categories list only those that occur, with counts, most frequent first then by name", () => {
  expect(categories(all)).toEqual([{ name: "Tools", count: 2 }, { name: "Media", count: 1 }, { name: "Security", count: 1 }]);
});

test("an unknown category id shows with a capital; a sentence that repeats the title is left out", () => {
  expect(["office", "Media", "x"].map(capitalise)).toEqual(["Office", "Media", "X"]);
  expect(repeatsTitle("Version 1.2.0 is available.", "1.2.0")).toBe(true);
  expect(repeatsTitle("The update to 1.0.0 failed.", "1.0.0")).toBe(true);
  expect(repeatsTitle("Zorec checked it: function and security are fine.", "1.7.0")).toBe(false);
  expect(repeatsTitle("1.7.0 passed, but the probe on /health differs from the running version.", "1.7.0")).toBe(false);
});
