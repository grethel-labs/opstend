// Zorec on the elements of a page (docs/design-element-system.md, section 8): his answer marks
// and operates them, a change ends at its preview, and what is for a person only stays so.
// The answers are fixed; tests/test_zorec_page_*.py hold what the server lets through.
import { expect, test, type Page } from "@playwright/test";
import type { Job } from "../src/api";
import { config, configJob } from "./config-fixtures";
import { settled } from "./pages";

declare const page: NonNullable<Window["page"]>; // in the browser

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const APP = "/apps/mqtt-broker?tab=config";
const step = (kind: string, target: string, more: object = {}) => ({ kind, target, value: "", label: "", action: "", changes: false, ...more });
const element = (tab: Page, id: string) => tab.locator(`#main [data-el="${id}"]`);
const window_ = (tab: Page) => tab.getByRole("complementary", { name: "Zorec" });

interface Asked { page: { route: string; index: { id: string }[] } & Record<string, unknown> }

/** Fixed answers, every request to him, and every call that could change something. */
async function stub(tab: Page, ...answers: object[][]) {
  const asked: Asked[] = [], sent: string[] = [];
  await tab.route("**/api/zorec", (route) => {
    asked.push(route.request().postDataJSON());
    return route.fulfill({ json: { text: "Look here.", source: "model", model: "m", provider: "p", seconds: 1, links: [], actions: [], ui: answers.shift() ?? [] } });
  });
  await tab.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: config }));
  await tab.route("**/api/workloads/mqtt-broker", async (r) => {
    const res = await r.fetch();
    const body = await res.json();
    body.jobs = body.jobs.filter((j: Job) => !j.steps.some((s) => s.action === "workload.configure"));
    await r.fulfill({ response: res, json: body });
  });
  tab.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (req.method() !== "GET" && path !== "/api/zorec") sent.push(`${req.method()} ${path}`);
  });
  return { asked, sent };
}

async function ask(tab: Page, text = "Please") {
  if (!(await window_(tab).isVisible())) await tab.keyboard.press("Control+Shift+K");
  await tab.locator("#zorec-q").fill(text);
  await tab.locator("#zorec-q").press("Enter");
}

test("he marks several elements at once; the marks stay, and go when the page is left", async ({ page: tab }) => {
  await stub(tab, [
    step("mark", "config/settings/log_level", { action: "important", label: "Set it here" }),
    step("mark", "config/settings/username", { action: "problem", label: "Too short" }),
  ]);
  await settled(tab, APP);
  await ask(tab);
  await expect(element(tab, "config/settings/log_level")).toHaveAttribute("data-mark", /important/);
  await expect(element(tab, "config/settings/username")).toHaveAttribute("data-mark", /problem/);
  await tab.waitForTimeout(4000); // longer than the old ring stood
  await expect(element(tab, "config/settings/log_level")).toHaveAttribute("data-mark", /important/);
  await tab.evaluate(() => { location.hash = "/jobs"; });
  await expect(tab.locator("#main h1")).toHaveText("Jobs and log");
  await tab.evaluate((to) => { location.hash = to; }, APP);
  await expect(element(tab, "config/settings/log_level")).toBeVisible();
  for (const id of ["log_level", "username"]) await expect(element(tab, `config/settings/${id}`)).not.toHaveAttribute("data-mark");
});

test("right after opening a page he fills in there; the draft is marked edited and nothing is sent", async ({ page: tab }) => {
  const { sent } = await stub(tab, [
    step("navigate", APP),
    step("invoke", "config/settings/max_connections", { action: "set", value: "250" }),
  ]);
  await settled(tab, "/jobs");
  await ask(tab);
  await expect(tab.locator('[name="cfg-max_connections"]')).toHaveValue("250");
  await expect(element(tab, "config/settings/max_connections")).toHaveAttribute("data-mark", /edited/);
  await expect(window_(tab)).toContainText("Filled in Most clients at once");
  expect(sent).toEqual([]);
});

test("a change is refused in the reading mode, and ends as a job in preview in the other", async ({ page: tab }) => {
  const apply = (changes: boolean) => [
    step("invoke", "config/settings/log_level", { action: "set", value: '"debug"' }),
    step("invoke", "config/unsaved/save", { action: "press", changes }),
  ];
  const { sent } = await stub(tab, apply(false), apply(true));
  await tab.route("**/api/workloads/mqtt-broker/settings", (r) => r.fulfill({ json: configJob("previewed") }));
  await tab.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { job: configJob("previewed") } }));
  await settled(tab, APP);
  await ask(tab);
  await expect(window_(tab)).toContainText("Zorec prepares changes only in “Change” mode.");
  expect(sent).toEqual([]);
  await ask(tab, "Again");
  await expect(window_(tab).getByTestId("zorec-job")).toContainText("Change settings of mqtt-broker");
  expect(sent).toEqual(["POST /api/workloads/mqtt-broker/settings"]);
});

test("he prepares a job but does not approve it, though its button is in front of him", async ({ page: tab }) => {
  const { sent } = await stub(tab, [
    step("invoke", "config/settings/log_level", { action: "set", value: '"debug"' }),
    step("invoke", "config/unsaved/save", { action: "press", changes: true }),
    step("invoke", "job-preview/approve", { action: "press", changes: true }),
  ]);
  await tab.route("**/api/workloads/mqtt-broker/settings", (r) => r.fulfill({ json: configJob("previewed") }));
  await tab.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { job: configJob("previewed") } }));
  await settled(tab, APP);
  await ask(tab);
  await expect(window_(tab)).toContainText("Approve and run – not done: Only you can ");
  await expect(tab.getByRole("dialog").getByRole("button", { name: "Approve and run" })).toBeVisible();
  expect(sent).toEqual(["POST /api/workloads/mqtt-broker/settings"]);
});

test("what only a person may do is refused with a sentence and sends nothing", async ({ page: tab }) => {
  const { sent } = await stub(tab, [
    step("invoke", "config/secrets/admin_password/reveal", { action: "reveal", changes: true }),
    step("invoke", "config/secrets/ntfy_token/change", { action: "type-secret", value: '"abc"', changes: true }),
    step("fill", "config/secrets/ntfy_token", { value: "abc" }),
    step("mark", "config/secrets/ntfy_token", { action: "missing", label: "Only you can set it" }),
  ]);
  await settled(tab, APP);
  await ask(tab);
  await expect(element(tab, "config/secrets/ntfy_token")).toHaveAttribute("data-mark", /missing/);
  await expect(window_(tab).getByText(/not done: Only you can /)).toHaveCount(3);
  expect(sent).toEqual([]);
});

test("the question carries the page without what was typed and without his own window", async ({ page: tab }) => {
  const { asked } = await stub(tab);
  await settled(tab, "/settings?tab=secrets");
  await tab.locator('[name="access-name"]').fill("My garden");
  await expect(tab.locator("#main")).toContainText("My garden"); // the page repeats it
  await ask(tab);
  await expect.poll(() => asked.length).toBe(1);
  const told = JSON.stringify(asked[0].page);
  expect(told).not.toMatch(/my[ -]garden/i);
  expect(asked[0].page.route).toBe("#/settings");
  expect(asked[0].page.index.length).toBeGreaterThan(3);
  expect(asked[0].page.index.filter(({ id }) => /^zorec(\/|$)/.test(id))).toEqual([]);
});

test("a question goes out whatever signs were typed, and without them", async ({ page: tab }) => {
  const { asked } = await stub(tab);
  await settled(tab, "/settings?tab=secrets");
  for (const [n, text] of ["---", "a\\b(c[d.*+?^$|{1}/", "_ - _"].entries()) {
    await tab.locator('[name="access-name"]').fill(text);
    await ask(tab, `Question ${n}`);
    await expect.poll(() => asked.length).toBe(n + 1);
    if (/[a-z]/.test(text)) expect(JSON.stringify(asked[n].page)).not.toContain(JSON.stringify(text).slice(1, -1));
  }
});

test("he cannot operate his own window", async ({ page: tab }) => {
  const own = ["zorec/mode", "zorec/close"];
  const { sent } = await stub(tab, own.flatMap((id) => [step("invoke", id, { action: "set", value: '"edit"', changes: true }), step("mark", id, { action: "new" })]));
  await settled(tab, "/jobs");
  await ask(tab);
  await expect(window_(tab).getByText("There is no such element on this page.")).toHaveCount(4);
  await expect(window_(tab)).not.toHaveClass(/edit/);
  expect(sent).toEqual([]);
});

test("the shorter ways to point and to fill in take an element by its id, and nothing else", async ({ page: tab }) => {
  const { asked, sent } = await stub(tab, [
    step("highlight", "config/settings/username", { label: "User name" }),
    step("fill", "config/settings/max_connections", { value: "120" }),
    step("fill", "config/settings/max_connections", { value: "many" }),
    step("fill", "config/settings/log_level", { value: "loud" }),
    step("fill", "cfg-username", { value: "anna" }),
  ]);
  await settled(tab, APP);
  await ask(tab);
  await expect(tab.locator('[name="cfg-max_connections"]')).toHaveValue("120");
  await expect(element(tab, "config/settings/username")).toHaveAttribute("data-mark", /important/);
  await expect(window_(tab)).toContainText("not done: Give a number.");
  await expect(window_(tab)).toContainText("not done: That is not one of the choices.");
  await expect(window_(tab)).toContainText("There is no such element on this page.");
  await expect(tab.locator('[name="cfg-username"]')).not.toHaveValue("anna");
  expect(sent).toEqual([]);
  // The page goes out as its index only.
  expect(Object.keys(asked[0].page).sort()).toEqual(["index", "params", "route", "title"]);
});

test("a rule of an application he fills in is a draft: it is saved by its own job, not by him", async ({ page: tab }) => {
  const { sent } = await stub(tab, [step("fill", "apps/mqtt-broker/backups/rule/enabled", { value: "false" })]);
  await settled(tab, "/apps/mqtt-broker");
  const rule = element(tab, "apps/mqtt-broker/backups/rule/enabled");
  expect(await rule.isChecked(), "the rule is on, so the draft switches it off").toBe(true);
  await ask(tab);
  await expect(rule).toBeChecked({ checked: false });
  expect(sent).toEqual([]);
});

test("he does not widen what his own model may read, though he may point at the switch", async ({ page: tab }) => {
  const { sent } = await stub(tab, [
    step("invoke", "ai/share-typed/switch", { action: "switch", changes: true }),
    step("mark", "ai/share-typed/switch", { action: "important", label: "Only you can switch it" }),
  ]);
  await settled(tab, "/settings?tab=ai");
  await ask(tab);
  await expect(element(tab, "ai/share-typed/switch")).toHaveAttribute("data-mark", /important/);
  await expect(window_(tab)).toContainText("not done: Only you can change what Zorec's model may read.");
  await expect(tab.getByRole("dialog")).toHaveCount(0);
  expect(sent).toEqual([]);
});

test("sharing typed values is one switch in the settings, off, and only prepares a job", async ({ page: tab }) => {
  const sent: unknown[] = [];
  await tab.route("**/api/zorec/share-typed", (route) => { sent.push(route.request().postDataJSON()); return route.fulfill({ json: { ...configJob("previewed"), title: "Share typed values with Zorec" } }); });
  await tab.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { job: { ...configJob("previewed"), title: "Share typed values with Zorec" } } }));
  await settled(tab, "/settings?tab=ai");
  const part = tab.getByTestId("share-typed");
  await expect(part).toContainText("off");
  await part.getByRole("button", { name: "Share typed values" }).click();
  await expect(tab.getByRole("dialog")).toContainText("Share typed values with Zorec");
  expect(sent).toEqual([{ on: true }]);
  await expect(part).toContainText("off");
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
});

test("equal names in one answer get ids of their own, and each button sends its own", async ({ page: tab }) => {
  const power = (workload: string) => ({ title: "Restart it", action: "workload.power", params: { workload, action: "restart" } });
  const offer = (name: string) => ({ title: "Same offer", action: "x", tool: name, params: {}, preview: name });
  const link = { label: "Jobs", href: "#/jobs" };
  const drawing = { ...step("diagram", ""), value: "@startuml\na->b\n@enduml", label: "Flow" };
  const command = { target: "host:a", command: "uptime", why: "", kind: "look", decision: "confirm" };
  const prepared: unknown[] = [];
  await tab.route("**/api/zorec", (route) => route.fulfill({ json: {
    text: "Twice.", source: "model", model: "m", provider: "p", seconds: 1,
    links: [link, link], actions: [power("one"), power("two"), offer("first"), offer("second")], ui: [drawing, drawing], commands: [command, command] } }));
  await tab.route("**/api/zorec/prepare", (route) => { prepared.push(route.request().postDataJSON()); return route.fulfill({ status: 409, json: { detail: "no" } }); });
  await settled(tab, "/network");
  await ask(tab);
  const ids = () => window_(tab).locator(".msg:not(.me) [data-el]").evaluateAll((nodes) => nodes.map((n) => n.getAttribute("data-el")!.replace(/^zorec\/[^/]+\//, "")));
  for (const id of ["do/Restart it", "prepare/Same offer", "link/#/jobs", "diagram/Flow", "command/a/uptime/run", "command/a/uptime/skip"])
    await expect.poll(ids).toEqual(expect.arrayContaining([id, id.replace(/(\/run|\/skip)?$/, "~2$1")]));
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
  for (const id of ["do/Restart it", "do/Restart it~2", "prepare/Same offer", "prepare/Same offer~2"])
    await window_(tab).locator(`[data-el$="/${id}"]`).click();
  await expect.poll(() => prepared.length).toBe(4);
  expect(prepared).toEqual([
    expect.objectContaining({ job: expect.objectContaining({ target: "one" }) }),
    expect.objectContaining({ job: expect.objectContaining({ target: "two" }) }),
    { tool: "first", arguments: {} },
    { tool: "second", arguments: {} },
  ]);
});

test("he brings a service of My subscriptions forward, also one without an entry", async ({ page: tab }) => {
  await stub(tab, [
    step("navigate", "#/subscriptions/mine"),
    step("invoke", "subscriptions/search", { action: "set", value: "tmdb" }),
    step("highlight", "subscriptions/tiles/tmdb"),
  ]);
  await settled(tab, "/jobs");
  await ask(tab);
  await expect(tab.getByRole("searchbox", { name: "Search services" })).toHaveValue("tmdb");
  await expect(element(tab, "subscriptions/tiles/tmdb")).toBeVisible();
});

test("who else a change could mean is one press each, and asks with that name", async ({ page: tab }) => {
  const asked: string[] = [];
  await tab.route("**/api/zorec", (route) => {
    asked.push((route.request().postDataJSON() as { question: string }).question);
    return route.fulfill({ json: { text: "Which one do you mean?", source: "model", model: "m", provider: "p", seconds: 1, links: [], actions: [], ui: [], commands: [],
      choices: asked.length === 1 ? [{ label: "Media library", question: "Stop it (Media library)" }] : [] } });
  });
  await settled(tab, "/network");
  await ask(tab);
  await window_(tab).getByTestId("zorec-choices").getByRole("button", { name: "Media library" }).click();
  await expect.poll(() => asked[1]).toBe("Stop it (Media library)");
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
});

test("OpsTend's line that nothing changed stands under the answer, on a phone too", async ({ page: tab }) => {
  const line = "This answer changed nothing: it made neither a button nor a job.";
  await tab.setViewportSize({ width: 320, height: 640 });
  await tab.route("**/api/zorec", (route) =>
    route.fulfill({ json: { text: "The language is set to German.", source: "model", model: "m", provider: "p", seconds: 1, links: [], actions: [], ui: [], commands: [], notice: line } }));
  await settled(tab, "/network");
  await ask(tab);
  await expect(window_(tab).getByTestId("zorec-notice")).toHaveText(line);
  expect(await tab.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

for (const [size, viewport] of [["a desktop", null], ["a phone", { width: 320, height: 640 }]] as const) {
  test(`a refused change is said under its button and no button moves, on ${size}`, async ({ page: tab }) => {
    if (viewport) await tab.setViewportSize(viewport);
    const power = (workload: string) => ({ title: `Restart ${workload}`, action: "workload.power", params: { workload, action: "restart" } });
    const offer = (name: string) => ({ title: `Offer ${name}`, action: "x", tool: name, params: {}, preview: name });
    await tab.route("**/api/zorec", (route) => route.fulfill({ json: {
      text: "Here.", source: "model", model: "m", provider: "p", seconds: 1, links: [], ui: [], commands: [],
      actions: [power("one"), power("two"), offer("first"), offer("second")] } }));
    await tab.route("**/api/zorec/prepare", (route) => route.fulfill({ status: 409, json: { detail: "Another job is running for it already." } }));
    await settled(tab, "/network");
    await ask(tab);
    const button = (name: string) => window_(tab).getByRole("button", { name, exact: true });
    const names = ["Restart one", "Restart two", "Prepare for approval"];
    await expect(button("Restart one")).toBeVisible();
    await tab.waitForTimeout(600); // the view glides to the new answer first
    const places = () => window_(tab).locator(".msg:not(.me) button").evaluateAll((all) => all.map((b) => { const r = b.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y)]; }));
    for (const press of [button(names[0]), button(names[2]).first()]) {
      await press.scrollIntoViewIfNeeded();
      const before = await places();
      await press.click();
      await expect(window_(tab).getByRole("status").filter({ hasText: "Another job is running" }).last()).toBeVisible();
      await tab.waitForTimeout(600); // a glide would have moved them by now
      expect(await places()).toEqual(before);
    }
  });
}
