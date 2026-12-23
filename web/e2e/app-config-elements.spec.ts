// The elements of an application's settings (docs/design-element-system.md): what the index of the
// page holds, what a mark says, and that nothing Zorec does changes anything.
import { expect, test, type Page } from "@playwright/test";
import type { Job } from "../src/api";
import { config, configJob } from "./config-fixtures";

declare const page: NonNullable<Window["page"]>; // in the browser

const TAB = "/#/apps/media-library?tab=config";

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page: tab }) => tab.unrouteAll({ behavior: "ignoreErrors" }));

async function open(tab: Page, path = TAB) {
  await tab.goto(path);
  await tab.getByTestId("cfg-row-language").waitFor();
  await tab.evaluate(() => page.ready());
}

/** The application's values from the fixtures, and no settings job another test has under way
 * on the shared demo server: that would lock the form. */
async function fixed(tab: Page) {
  await tab.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: config }));
  await tab.route("**/api/workloads/mqtt-broker", async (r) => {
    const res = await r.fetch();
    const body = await res.json();
    body.jobs = body.jobs.filter((j: Job) => !j.steps.some((s) => s.action === "workload.configure"));
    await r.fulfill({ response: res, json: body });
  });
}

test("every value is one element with a stable id and a name; no secret's value is in the index", async ({ page: tab }) => {
  await open(tab);
  await tab.getByTestId("cfg-row-admin_password").getByRole("button", { name: "Show" }).click();
  const shown = tab.getByTestId("cfg-row-admin_password").locator(".secret-value");
  const value = await shown.innerText();
  expect(value).not.toBe("");
  const index = await tab.evaluate(async () => { await page.ready(); return page.index(); });
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
  expect(index.every((entry) => entry.name)).toBe(true);
  const settings = index.filter((entry) => entry.kind === "setting" || entry.kind === "secret").map((entry) => entry.id);
  expect(settings).toContain("config/settings/language");
  expect(settings).toContain("config/secrets/admin_password");
  expect(JSON.stringify(index)).not.toContain(value);
});

test("a typed value is marked edited as long as it is not saved", async ({ page: tab }) => {
  await fixed(tab);
  await tab.goto("/#/apps/mqtt-broker?tab=config");
  const row = tab.getByTestId("cfg-row-max_connections");
  await tab.locator('[name="cfg-max_connections"]').fill("101");
  await expect(row).toHaveAttribute("data-mark", /edited/);
  await tab.getByTestId("cfg-band").getByRole("button", { name: "Discard" }).click();
  await expect(row).not.toHaveAttribute("data-mark", /edited/);
});

test("Zorec fills in as a draft, may not type a secret, and only applying asks for the job's preview", async ({ page: tab }) => {
  await fixed(tab);
  const sent: string[] = [];
  tab.on("request", (req) => { if (req.method() !== "GET" && !req.url().includes("/api/zorec")) sent.push(`${req.method()} ${new URL(req.url()).pathname}`); });
  await tab.goto("/#/apps/mqtt-broker?tab=config");
  await tab.getByTestId("cfg-row-log_level").waitFor();
  const set = await tab.evaluate(() => page.invoke("config/settings/log_level", "set", "debug"));
  expect(set).toEqual({ ok: true });
  await expect(tab.getByTestId("cfg-band")).toBeVisible();
  const secret = await tab.evaluate(() => page.invoke("config/secrets/ntfy_token/change", "type-secret"));
  expect(secret.ok).toBe(false);
  expect(sent).toEqual([]);
  await tab.route("**/api/workloads/mqtt-broker/settings", (r) => r.fulfill({ json: configJob("previewed") }));
  const applied = await tab.evaluate(() => page.invoke("config/unsaved/save", "press"));
  expect(applied).toEqual({ ok: true, job: "job-config-1" });
  await expect(tab.getByRole("dialog")).toContainText("Change the settings on a copy first");
  expect(sent).toEqual(["POST /api/workloads/mqtt-broker/settings"]);
});

test("a link to one setting scrolls to it and marks it", async ({ page: tab }) => {
  await open(tab, `${TAB}&el=config/settings/language`);
  const row = tab.getByTestId("cfg-row-language");
  await expect(row).toHaveAttribute("data-mark", /important/);
  await expect(row).toBeInViewport();
});

test("a password whose state the page does not know is not called empty", async ({ page: tab }) => {
  await tab.goto("/#/apps/mqtt-broker");
  await tab.locator('[name="change-password"]').waitFor();
  const entry = await tab.evaluate(async () => { await page.ready(); return page.index().find((e) => e.id === "app/settings/password"); });
  expect(entry?.kind).toBe("secret");
  expect(entry?.state).not.toBe("empty");
});
