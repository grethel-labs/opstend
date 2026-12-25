// Unit tests of the tab Settings and secrets: what counts as a change, what is sent, what an import may fill.
import { expect, test } from "@playwright/test";
import { activeJob, BLOCK_ORDER, body, ended, parseImport, pendingCount, pendingFromJob, visibleBlocks, type Pending } from "../src/config/model";
import type { Job } from "../src/api";
import type { AppConfig, ConfigItem } from "../src/config/types";

const item = (name: string, over: Partial<ConfigItem> = {}): ConfigItem => ({
  name, label: name, help: "", type: "string", options: [], value: "x", set: true, required: false, origin: "default",
  editable: true, why_not: null, revealable: false, changed_at: null, targets: [], subscription: null, ...over,
});
const config: AppConfig = {
  application: "music", adapter_version: "1.0.0", openbao: { path: "opstend/apps/music/", state: "ready" }, secrets_held: 2,
  blocks: [
    { kind: "services", items: [item("ai-model", { origin: "service", editable: false })] },
    { kind: "secrets", items: [item("token", { type: "secret", value: null }), item("db", { type: "secret", value: null, origin: "generated", editable: false })] },
    { kind: "subscriptions", items: [] },
    { kind: "settings", items: [item("tz", { value: "UTC" }), item("debug", { type: "boolean", value: false }), item("port", { type: "number", value: 80 }), item("newer", { editable: false, why_not: "later" })] },
  ],
  needs: [], history: [],
};
const empty: Pending = { settings: {}, secrets: {}, subscriptions: {} };
const job = (state: string, params: Record<string, unknown> = { settings: { tz: "x" }, secrets: { token: "id-1" } }, action = "workload.configure"): Job => ({
  id: "j1", title: "", category: "", target: "workload/m", reason: "", requested_by: "", state, fingerprint: "", approved_by: null,
  created_at: "", updated_at: "", not_before: null, message: "",
  steps: [{ action, params, title: "", state: "", effect: "", error: null, started_at: null, finished_at: null }],
});

test("blocks come in the order settings, secrets, subscriptions, services, and an empty block is left out", () => {
  expect(BLOCK_ORDER).toEqual(["settings", "secrets", "subscriptions", "services"]);
  expect(visibleBlocks(config).map((b) => b.kind)).toEqual(["settings", "secrets", "services"]);
});

test("a change counts once per setting, typed secrets only when something was typed", () => {
  expect(pendingCount(empty)).toBe(0);
  expect(pendingCount({ settings: { tz: "Europe/Berlin", debug: true }, secrets: { token: "", other: "s3cret" }, subscriptions: { spotify: "household" } })).toBe(4);
});

test("Apply sends settings, typed secrets and subscription choices, nothing empty", () => {
  expect(body({ settings: { tz: "Europe/Berlin" }, secrets: { token: "abc", other: "" }, subscriptions: {} })).toEqual({ settings: { tz: "Europe/Berlin" }, secrets: { token: "abc" } });
  expect(body({ settings: {}, secrets: {}, subscriptions: { spotify: "person:anna" } })).toEqual({ settings: {}, secrets: {}, subscriptions: { spotify: "person:anna" } });
});

test("the job of this tab is the newest settings job that is not over yet", () => {
  expect(activeJob([job("succeeded"), job("running")])?.state).toBe("running");
  expect(activeJob([job("awaiting_approval")])?.state).toBe("awaiting_approval");
  expect(activeJob([job("previewed")])).toBeNull(); // a preview nobody approved is not shown after a reload
  expect(activeJob([job("running", {}, "workload.restart")])).toBeNull();
  expect(["succeeded", "failed", "rolled_back", "rejected", "cancelled"].every((s) => ended(s))).toBe(true);
  expect(["previewed", "awaiting_approval", "scheduled", "running", "verifying"].some((s) => ended(s))).toBe(false);
});

test("after a reload the marked rows come from the waiting job: names only, never values", () => {
  expect(pendingFromJob(job("running"))).toEqual(["tz", "token"]);
  expect(pendingFromJob(job("running", {}))).toEqual([]);
});

test("an import fills only settings that can be changed and differ", () => {
  const file = JSON.stringify({ adapter: "music-assistant", adapter_version: "1.0.0", settings: { tz: "Europe/Berlin", debug: false, port: "8080", newer: "x", unknown: 1, token: "no" }, left_out: ["token"] });
  const got = parseImport(file, "music-assistant", config);
  expect(got).toEqual({ settings: { tz: "Europe/Berlin", port: 8080 }, skipped: ["newer", "unknown", "token"] });
});

test("an import of a foreign or broken file changes nothing", () => {
  expect(parseImport("{not json", "music-assistant", config)).toEqual({ error: "broken" });
  expect(parseImport(JSON.stringify({ adapter: "jellyfin", settings: {} }), "music-assistant", config)).toEqual({ error: "foreign", adapter: "jellyfin" });
  expect(parseImport(JSON.stringify({ adapter: "music-assistant" }), "music-assistant", config)).toEqual({ error: "broken" });
});
