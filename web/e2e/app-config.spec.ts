// The tab Settings and secrets of an application (docs/design-app-config.md), walked to the end of
// each path: change, Apply, the job's dialog, approval, the band until the job is over.
// The answers of the configuration endpoints come from e2e/config-fixtures.ts, the rest from the demo.
import { expect, test, type Page } from "@playwright/test";
import { config, configJob, exported } from "./config-fixtures";
import type { AppConfig } from "../src/config/types";
import type { Job } from "../src/api";

const TAB = "/#/apps/mqtt-broker?tab=config";

// The service worker would answer some requests itself, past the answers set up here.
test.use({ serviceWorkers: "block" });

// A page still loads while its test ends; the answers set up here must not outlive it.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

type Mock = { config: AppConfig; job: string | null; detailJob?: string; sent: unknown[]; requests: string[] };

async function mock(page: Page, over: Partial<Mock> = {}): Promise<Mock> {
  const m: Mock = { config, job: null, sent: [], requests: [], ...over };
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: m.config }));
  await page.route("**/api/workloads/mqtt-broker/config/export", (r) => r.fulfill({ json: exported }));
  await page.route("**/api/workloads/mqtt-broker/settings", async (r) => {
    m.sent.push(r.request().postDataJSON());
    m.job = "previewed";
    await r.fulfill({ json: configJob("previewed") });
  });
  // A job read again carries what it changes: names of settings, ids of secrets, never values.
  // As the server answers it: the job with its events.
  await page.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { events: [], job: m.detailJob
    ? configJob(m.job ?? "previewed", { log_level: "debug" }, { ntfy_token: "secret-id-1" }) : configJob(m.job ?? "previewed") } }));
  await page.route("**/api/jobs/job-config-1/approve", async (r) => {
    m.job = "running";
    await r.fulfill({ json: configJob("running") });
  });
  await page.route("**/api/workloads/mqtt-broker", async (r) => {
    const res = await r.fetch();
    if (!res.ok()) return r.fulfill({ response: res }); // the server's own refusal, unchanged
    const body = await res.json();
    // Only the jobs the test sets up: a settings job another test left on the shared demo server
    // (one waiting for approval) would lock the form and show the band here.
    body.jobs = (body.jobs ?? []).filter((j: Job) => !j.steps.some((s) => s.action === "workload.configure"));
    if (m.detailJob) body.jobs = [configJob(m.detailJob, { log_level: "debug" }, { ntfy_token: "secret-id-1" }), ...body.jobs];
    await r.fulfill({ response: res, json: body });
  });
  page.on("request", (req) => { if (req.method() !== "GET") m.requests.push(`${req.method()} ${new URL(req.url()).pathname}`); });
  return m;
}

async function as(page: Page, role: "viewer" | "operator" | "admin") {
  await page.route("**/api/session", async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, json: { ...(await res.json()), role } });
  });
}

const row = (page: Page, name: string) => page.getByTestId(`cfg-row-${name}`);
const band = (page: Page) => page.getByTestId("cfg-band");

test("the tab lists every value in four blocks with origin and where it goes, secrets only as dots", async ({ page }) => {
  await mock(page);
  await page.goto("/#/apps/mqtt-broker");
  await page.getByRole("link", { name: "Settings and secrets" }).click();
  await expect(page).toHaveURL(/tab=config/);
  await expect(page.getByRole("heading", { level: 2 })).toContainText(["Needs you", "Settings", "Secrets", "Subscription credentials", "Connected services", "Where it lies", "History"]);
  // No button of a subscription credential leads nowhere: it is chosen with its subscription.
  await expect(row(page, "tmdb_key")).toContainText("From a subscription");
  await expect(row(page, "tmdb_key").getByRole("button")).toHaveCount(0);
  // An administrator's Show on a locked row looks like any button.
  const show = row(page, "admin_password").getByRole("button", { name: "Show" });
  expect(await show.evaluate((b) => getComputedStyle(b).color)).toBe(await page.getByRole("button", { name: "Export settings" }).evaluate((b) => getComputedStyle(b).color));
  await expect(row(page, "username")).toContainText("Set by a person");
  await expect(row(page, "username")).toContainText("MQTT_USERNAME · all services");
  await expect(row(page, "log_level")).toContainText("LOG_LEVEL · service broker");
  // A path breaks only after "/", and carries its full name.
  const path = row(page, "allow_anonymous").locator("code");
  await expect(path).toHaveAttribute("title", "/mosquitto/config/mosquitto.conf");
  expect(await path.locator("wbr").count()).toBe(3);
  await expect(row(page, "allow_anonymous")).toContainText("/mosquitto/config/mosquitto.conf");
  await expect(row(page, "max_connections")).toContainText("set-limit");
  await expect(row(page, "admin_password")).toContainText("Generated");
  await expect(row(page, "admin_password")).toContainText("••••••••");
  await expect(row(page, "database_url")).toContainText("Composed");
  await expect(row(page, "ntfy_token")).toContainText("not set");
  await expect(row(page, "ai-model")).toContainText("From a service");
  await expect(row(page, "ai-model").getByRole("link", { name: "Set up Inference" })).toHaveAttribute("href", /tab=inference/);
  // A setting of a newer adapter version is greyed with its reason and cannot be changed.
  await expect(row(page, "bridge")).toContainText("Comes with version 1.3.0");
  await expect(row(page, "bridge").locator("input, select")).toHaveCount(0);
  await expect(row(page, "bridge")).toHaveClass(/fixed/);
  await expect(row(page, "bridge").locator(".cfg-lock")).toContainText("Cannot be changed here: Comes with version 1.3.0");
  await expect(page.getByTestId("cfg-needs")).toContainText("Key for notifications is required and not set.");
  await expect(page.getByTestId("cfg-where")).toContainText("opstend/apps/mqtt-broker/");
  await expect(page.getByTestId("cfg-history")).toContainText("ben");
  await expect(page.getByTestId("cfg-history").getByRole("link").first()).toHaveAttribute("href", /jobs\/job-old-1/);
  expect(await page.content()).not.toContain("secret-id"); // no secret material anywhere
});

test("with many targets the drawing shortens, and the whole list is one press away", async ({ page }) => {
  const names = ["MQTT_A", "MQTT_B", "MQTT_C", "MQTT_D", "MQTT_E", "MQTT_F"];
  const many: AppConfig = { ...config, blocks: config.blocks.map((b) => (b.kind !== "settings" ? b
    : { ...b, items: b.items.map((i, n) => (n === 0 ? { ...i, targets: names.map((name) => ({ kind: "env" as const, name, service: "bridge" })) } : i)) })) };
  await page.setViewportSize({ width: 390, height: 844 });
  await mock(page, { config: many });
  await page.goto(TAB);
  const where = page.locator(".cfg-where");
  await expect(where).toContainText("MQTT_A, MQTT_B, MQTT_C (more: 3)");
  await page.getByRole("button", { name: "Show all targets" }).click();
  const list = page.getByRole("dialog", { name: "Where the values go" });
  for (const name of names) await expect(list).toContainText(name);
  await list.getByRole("button", { name: "Close" }).click();
  await expect(list).toBeHidden();
});

test("a viewer sees the page without anything to change or show", async ({ page }) => {
  await as(page, "viewer");
  await mock(page);
  await page.goto(TAB);
  await expect(row(page, "username")).toContainText("opstend");
  await expect(page.locator('[name^="cfg-"]')).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^(Show|Set|Change|Import|Export settings)$/ })).toHaveCount(0);
});

test("an operator changes values, the band counts them and Discard brings back what runs", async ({ page }) => {
  await as(page, "operator");
  const m = await mock(page);
  await page.goto(TAB);
  await expect(row(page, "admin_password").getByRole("button", { name: "Show" })).toHaveCount(0); // only administrators
  await expect(band(page)).toHaveCount(0);
  await page.locator('[name="cfg-log_level"]').selectOption("debug");
  await row(page, "ntfy_token").getByRole("button", { name: "Set" }).click();
  await page.locator('[name="cfg-ntfy_token"]').fill("made-up-lab-token");
  await expect(band(page)).toContainText("2 changes are not applied yet.");
  await expect(page.getByTestId("cfg-changes").getByRole("listitem")).toHaveText(["Log level: debug instead of info", "Key for notifications: a new value"]);
  await expect(band(page)).not.toContainText("made-up-lab-token");
  await expect(row(page, "log_level")).toHaveAttribute("data-changed", "true");
  await band(page).getByRole("button", { name: "Discard" }).click();
  await expect(band(page)).toHaveCount(0);
  await expect(page.locator('[name="cfg-log_level"]')).toHaveValue("info");
  expect(m.requests).toEqual([]);
});

test("Apply makes one job; after approval the band follows it until it is done", async ({ page }) => {
  const m = await mock(page);
  await page.goto(TAB);
  await page.locator('[name="cfg-log_level"]').selectOption("debug");
  await page.locator('[name="cfg-allow_anonymous"]').check();
  await row(page, "ntfy_token").getByRole("button", { name: "Set" }).click();
  await page.locator('[name="cfg-ntfy_token"]').fill("made-up-lab-token");
  await band(page).getByRole("button", { name: "Apply" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Change the settings on a copy first");
  expect(m.sent).toEqual([{ settings: { log_level: "debug", allow_anonymous: true }, secrets: { ntfy_token: "made-up-lab-token" } }]);
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/apps\/mqtt-broker\?tab=config/); // stays on the tab
  await expect(band(page)).toContainText("Being applied");
  await expect(band(page).getByRole("link", { name: "Open the job" })).toHaveAttribute("href", /jobs\/job-config-1/);
  await expect(page.getByRole("button", { name: "Apply" })).toHaveCount(0); // one job at a time
  m.config = { ...config, blocks: config.blocks.map((b) => b.kind !== "settings" ? b : { ...b, items: b.items.map((i) => i.name === "log_level" ? { ...i, value: "debug", origin: "person" as const } : i) }) };
  m.job = "succeeded";
  await expect(band(page)).toContainText("Applied", { timeout: 10_000 });
  await expect(page.locator('[name="cfg-log_level"]')).toHaveValue("debug");
  await expect(row(page, "log_level")).not.toHaveAttribute("data-changed", "true");
  expect(m.requests.filter((r) => r.startsWith("POST"))).toEqual(["POST /api/workloads/mqtt-broker/settings", "POST /api/jobs/job-config-1/approve"]);
});

for (const [state, text] of [["rolled_back", "Taken back"], ["failed", "Did not work"]] as const) {
  test(`a job that ends ${state} keeps the typed settings marked, drops typed secrets`, async ({ page }) => {
    const m = await mock(page);
    await page.goto(TAB);
    await page.locator('[name="cfg-log_level"]').selectOption("debug");
    await row(page, "ntfy_token").getByRole("button", { name: "Set" }).click();
    await page.locator('[name="cfg-ntfy_token"]').fill("made-up-lab-token");
    await band(page).getByRole("button", { name: "Apply" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Approve and run" }).click();
    await expect(band(page)).toContainText("Being applied");
    m.job = state;
    await expect(band(page)).toContainText(text, { timeout: 10_000 });
    await expect(band(page).getByRole("link", { name: "Open the job" })).toBeVisible();
    await expect(page.locator('[name="cfg-log_level"]')).toHaveValue("debug");
    await expect(row(page, "log_level")).toHaveAttribute("data-changed", "true");
    await expect(page.locator('[name="cfg-ntfy_token"]')).toHaveCount(0);
    await expect(band(page)).toContainText("1 change is not applied yet.");
    await expect(band(page).getByRole("button", { name: "Apply" })).toBeEnabled();
  });
}

test("a preview closed without approval is shown as prepared, never as applied", async ({ page }) => {
  await mock(page);
  await page.goto(TAB);
  await page.locator('[name="cfg-log_level"]').selectOption("debug");
  await band(page).getByRole("button", { name: "Apply" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(band(page)).toContainText("Prepared, not approved yet");
  await expect(band(page)).not.toContainText("Applied");
  await expect(row(page, "log_level")).toHaveAttribute("data-changed", "true");
});

test("after a reload a waiting job marks its rows by name and the band says it waits for approval", async ({ page }) => {
  await mock(page, { detailJob: "awaiting_approval", job: "awaiting_approval" });
  await page.goto(TAB);
  await expect(band(page)).toContainText("Waits for approval");
  await expect(row(page, "log_level")).toHaveAttribute("data-changed", "true");
  await expect(row(page, "ntfy_token")).toHaveAttribute("data-changed", "true");
  // The value is not in the job: what runs is shown, and nothing can be changed until the job is over.
  await expect(row(page, "log_level")).toContainText("info");
  await expect(page.locator('[name^="cfg-"]')).toHaveCount(0);
  await expect(band(page).getByRole("link", { name: "Open the job" })).toHaveAttribute("href", /jobs\/job-config-1/);
});

test("while OpenBao is down settings stay usable and secrets say they wait", async ({ page }) => {
  await mock(page, { config: { ...config, openbao: { ...config.openbao, state: "down" } } });
  await page.goto(TAB);
  await expect(page.getByTestId("cfg-openbao")).toContainText("OpenBao cannot be reached");
  await expect(row(page, "ntfy_token").getByRole("button", { name: "Set" })).toBeDisabled();
  await expect(row(page, "admin_password").getByRole("button", { name: "Show" })).toBeDisabled();
  await page.locator('[name="cfg-log_level"]').selectOption("debug");
  await expect(band(page).getByRole("button", { name: "Apply" })).toBeEnabled();
});

test("an administrator shows a generated secret; it is recorded by the server and can be hidden again", async ({ page }) => {
  const m = await mock(page);
  await page.route("**/api/workloads/mqtt-broker/secrets/admin_password/reveal", (r) => r.fulfill({ json: { name: "admin_password", value: "made-up-shown-value" } }));
  await page.goto(TAB);
  await row(page, "admin_password").getByRole("button", { name: "Show" }).click();
  await expect(row(page, "admin_password")).toContainText("made-up-shown-value");
  await row(page, "admin_password").getByRole("button", { name: "Hide" }).click();
  await expect(row(page, "admin_password")).not.toContainText("made-up-shown-value");
  expect(m.requests).toEqual(["POST /api/workloads/mqtt-broker/secrets/admin_password/reveal"]);
});

test("export gives the plain settings and names the secrets left out; import fills the form only", async ({ page }) => {
  const m = await mock(page);
  await page.goto(TAB);
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export settings" }).click();
  expect((await download).suggestedFilename()).toBe("mqtt-broker-settings.json");
  await expect(page.getByTestId("cfg-all")).toContainText("Left out: admin_password, database_url, ntfy_token");
  const file = { ...exported, settings: { ...exported.settings, log_level: "warning", bridge: "x", ntfy_token: "no" } };
  await page.getByLabel("Import").setInputFiles({ name: "s.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(file)) });
  await expect(page.locator('[name="cfg-log_level"]')).toHaveValue("warning");
  await expect(band(page)).toContainText("1 change is not applied yet.");
  await expect(page.getByTestId("cfg-all")).toContainText("Not taken from the file: bridge, ntfy_token");
  expect(m.requests).toEqual([]);
});

test("an import of another application's file changes nothing", async ({ page }) => {
  await mock(page);
  await page.goto(TAB);
  await page.getByLabel("Import").setInputFiles({ name: "s.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify({ ...exported, adapter: "jellyfin" })) });
  await expect(page.getByTestId("cfg-all")).toContainText("This file is from jellyfin, not from this application.");
  await expect(band(page)).toHaveCount(0);
});

test("without the endpoint (404) there is no tab; another error shows the tab with the error", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.goto("/#/apps/mqtt-broker");
  await expect(page.getByRole("heading", { name: "Checks" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings and secrets" })).toHaveCount(0);
  await page.goto(TAB);
  await expect(page.getByRole("heading", { name: "Checks" })).toBeVisible();
  await page.unroute("**/api/workloads/mqtt-broker/config");
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ status: 500, json: { detail: "The state could not be read." } }));
  await page.goto("/#/apps/kuma");
  // The other application is on screen before going back: two changes of the address in a row
  // are one to the page, which then never asks again.
  await expect(page.getByRole("heading", { level: 1, name: "Uptime Kuma" })).toBeVisible();
  await page.goto(TAB);
  await expect(page.getByRole("link", { name: "Settings and secrets" })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("The state could not be read.");
});

test("the tab loads and follows a change while job events come faster than the server answers", async ({ page }) => {
  // A busy fleet: a job event every 100 ms, the configuration takes 400 ms to answer.
  await page.addInitScript(() => {
    class Busy extends EventTarget {
      onmessage: ((m: MessageEvent) => void) | null = null;
      private timer = window.setInterval(() => this.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ type: "job" }) })), 100);
      close() { window.clearInterval(this.timer); }
    }
    Object.defineProperty(window, "EventSource", { value: Busy });
  });
  await mock(page);
  let now = config;
  let asked = 0;
  await page.route("**/api/workloads/mqtt-broker/config", async (r) => {
    asked += 1;
    const json = now;
    await new Promise((done) => setTimeout(done, 400));
    await r.fulfill({ json });
  });
  await page.goto("/#/apps/mqtt-broker?tab=config");
  const level = page.locator('[name="cfg-log_level"]');
  await expect(level).toHaveValue("info");
  now = { ...config, blocks: config.blocks.map((b) => ({ ...b, items: b.items.map((i) => (i.name === "log_level" ? { ...i, value: "debug" } : i)) })) };
  await expect(level).toHaveValue("debug");
  const before = asked;
  await page.waitForTimeout(3000);
  expect(asked - before).toBeLessThanOrEqual(5); // once a second, not once per event
});
