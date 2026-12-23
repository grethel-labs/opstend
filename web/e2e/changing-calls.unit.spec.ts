import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { personCall, personOnly } from "../src/elements/person-only";
import * as calls from "./changing-calls";

// Every call of the web app that changes something is in exactly one group
// (docs/design-element-system.md, "Changes that are no job"):
//   job          prepares a job with a preview
//   person-only  Zorec never does it, not even as a preview
//   direct       changes the fleet or the settings at once today; becomes a job
//   discard      throws a proposal away
//   ask          asks or tests, changes nothing lasting
//   reads        a POST that only reads: creates no job and no audit entry, changes no setting
//                and nothing on a host; may refresh OpsTend's own picture of its hosts and look
//                up and check a public name. No path enters without a server test that holds
//                these limits (tests/test_preview_reads.py). "look" and "draft" may send these.
//   view         concerns only this person's view
// The groups were read from the web app and the descriptions of the API, not from a run.
const fixture: { computed: Record<string, string[]>; groups: Record<string, string[]> } =
  JSON.parse(readFileSync(new URL("./changing-calls.json", import.meta.url), "utf8"));
const { changingCalls } = calls;
const sorted = Object.values(fixture.groups).flat();

test("every changing call in the code is sorted into exactly one group", () => {
  const found = changingCalls();
  expect(found.length, "the calls are found at all").toBeGreaterThan(150);
  const inCode = [...new Set(found.flatMap((call) => fixture.computed[call] ?? [call]))].sort();
  expect(inCode.filter((call) => !sorted.includes(call)), "new calls: sort them into e2e/changing-calls.json").toEqual([]);
  expect(sorted.filter((call) => !inCode.includes(call)), "calls that are gone: take them out of e2e/changing-calls.json").toEqual([]);
  expect(Object.keys(fixture.computed).filter((call) => !found.includes(call)), "paths put together in the code that are gone").toEqual([]);
  expect(sorted.filter((call, i) => sorted.indexOf(call) !== i), "calls in two groups").toEqual([]);
});

test("the person-only group and the list in elements/person-only.ts say the same", () => {
  expect(sorted.filter(personCall).sort()).toEqual([...fixture.groups["person-only"]].sort());
});

test("no action of the person-only list gets through without by: \"person\"", () => {
  for (const call of fixture.groups["person-only"]) expect(personOnly({ name: "press", call }), call).toMatch(/^Only you can /);
  for (const name of ["approve", "reject", "reveal", "sign-out", "unseal"]) expect(personOnly({ name })).toMatch(/^Only you can /);
  expect(personOnly({ name: "press", by: "person" })).toBe("Only you can do this.");
  expect(personOnly({ name: "press", call: "POST /api/jobs/job-7/approve" }), "also with a real id").not.toBeNull();
  expect(personOnly({ name: "press" })).toBeNull();
  for (const [group, calls] of Object.entries(fixture.groups))
    if (group !== "person-only") for (const call of calls) expect(personOnly({ name: "press", call }), call).toBeNull();
});

test("the reader of the calls sees through types, templates and names", () => {
  const read = (text: string) => {
    const file = join(mkdtempSync(join(tmpdir(), "calls-")), "a.tsx");
    writeFileSync(file, text);
    return changingCalls([file]).map((call) => call.replace(/ \S*a\.tsx /, " a.tsx "));
  };
  expect(read('api.post<{ a: Array<() => void> }>("/api/x", { b: 1 })')).toEqual(["POST /api/x"]);
  expect(read("api.put(`/api/x/${encodeURIComponent(f(`a)${b}`))}/y`, body)")).toEqual(["PUT /api/x/{}/y"]);
  expect(read("const base = `/api/x/${id}`;\napi\n  .del(`${base}/z`)")).toEqual(["DELETE /api/x/{}/z"]);
  expect(read("api.post(path, body)")).toEqual(["POST a.tsx path"]);
  expect(() => read("const send = api.post;")).toThrow(/passed on/);
});

test("nothing but api.ts sends a changing request", () => {
  const { sources, SRC } = calls;
  for (const file of sources().filter((f) => f !== join(SRC, "api.ts")))
    expect(readFileSync(file, "utf8"), file).not.toMatch(/method:\s*["'`](POST|PUT|DELETE|PATCH)|sendBeacon|XMLHttpRequest/i);
});

test("look and draft may send GET and the reads, nothing that asks", () => {
  expect(fixture.groups.reads.length).toBeGreaterThan(0);
  for (const call of fixture.groups.reads) expect(calls.onlyReads(call, fixture.groups.reads), call).toBe(true);
  for (const call of fixture.groups.ask) expect(calls.onlyReads(call, fixture.groups.reads), call).toBe(false);
  expect(calls.onlyReads("GET /api/anything", [])).toBe(true);
  expect(calls.onlyReads("POST /api/hosts/h-1/read", ["POST /api/hosts/{}/read"]), "with a real id").toBe(true);
  expect(calls.onlyReads("POST /api/hosts/h-1/read/more", ["POST /api/hosts/{}/read"])).toBe(false);
});
