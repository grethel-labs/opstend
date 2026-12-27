// Leaving the settings of an application with values that are not applied yet: asked once, by
// every way out (opstend#726). The values come from the fixtures, the rest from the demo.
import { expect, test, type Page } from "@playwright/test";
import type { Job } from "../src/api";
import { config, configJob } from "./config-fixtures";

const APP = "/#/apps/mqtt-broker";
const TAB = `${APP}?tab=config`;

test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

/** The settings job as the server would answer it: none, then previewed, then running. */
async function mock(page: Page) {
  const made: { job: string | null } = { job: null };
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: config }));
  await page.route("**/api/workloads/mqtt-broker/settings", async (r) => {
    made.job = "previewed";
    await r.fulfill({ json: configJob("previewed") });
  });
  await page.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { events: [], job: configJob(made.job ?? "previewed") } }));
  await page.route("**/api/jobs/job-config-1/approve", async (r) => {
    made.job = "running";
    await r.fulfill({ json: configJob("running") });
  });
  await page.route("**/api/workloads/mqtt-broker", async (r) => {
    const res = await r.fetch();
    if (!res.ok()) return r.fulfill({ response: res });
    const body = await res.json();
    body.jobs = (body.jobs ?? []).filter((j: Job) => !j.steps.some((s) => s.action === "workload.configure"));
    await r.fulfill({ response: res, json: body });
  });
}

const field = (page: Page) => page.locator('[name="cfg-log_level"]');
const question = (page: Page) => page.getByRole("dialog", { name: "Leave this page?" });
const stay = (page: Page) => question(page).getByRole("button", { name: "Stay" });
const leaveIt = (page: Page) => question(page).getByRole("button", { name: "Leave and drop them" });

/** Come from the overview by its tab, as a person does, so that there is a page to go back to. */
async function typed(page: Page) {
  await mock(page);
  await page.goto(APP);
  await page.getByRole("link", { name: "Settings and secrets" }).click();
  await field(page).selectOption("debug");
  await expect(page.getByTestId("cfg-band")).toContainText("1 change is not applied yet.");
}

/** The question stands, the address and what was typed are as before. */
async function asked(page: Page) {
  await expect(question(page)).toBeVisible();
  await expect(question(page)).toContainText("1 change is not applied yet.");
  await expect(stay(page)).toBeFocused();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker\?tab=config$/);
}
async function kept(page: Page) {
  await expect(question(page)).toBeHidden();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker\?tab=config$/);
  await expect(field(page)).toHaveValue("debug");
}

const ways: [string, (page: Page) => Promise<unknown>, RegExp][] = [
  ["another tab of the application", (p) => p.getByRole("link", { name: "Overview", exact: true }).click(), /#\/apps\/mqtt-broker$/],
  ["a link in the sidebar", (p) => p.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: /^Jobs/ }).click(), /#\/jobs$/],
  ["the browser's back button", (p) => p.evaluate(() => history.back()), /#\/apps\/mqtt-broker$/],
];

for (const [name, go, there] of ways) {
  test(`${name}: asks, Stay keeps the values, the next try asks again, Leave drops them`, async ({ page }) => {
    await typed(page);
    await go(page);
    await asked(page);
    await stay(page).click();
    await kept(page);
    await go(page);
    await asked(page);
    await page.keyboard.press("Escape");
    await kept(page);
    await go(page);
    await asked(page);
    await leaveIt(page).click();
    await expect(page).toHaveURL(there);
    await expect(question(page)).toBeHidden();
    await page.goto(TAB);
    await expect(field(page)).toHaveValue("info");
  });
}

test("forward asks too, and leaving goes where forward would have gone", async ({ page }) => {
  await mock(page);
  await page.goto(TAB);
  await field(page).waitFor();
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await page.goBack();
  await field(page).selectOption("debug");
  await page.evaluate(() => history.forward());
  await asked(page);
  await stay(page).click();
  await kept(page);
  await page.evaluate(() => history.forward());
  await leaveIt(page).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await page.goBack();
  await expect(field(page)).toHaveValue("info");
});

test("reload and closing ask with the browser's own question, only while something is typed", async ({ page }) => {
  const seen: string[] = [];
  page.on("dialog", (d) => { seen.push(d.type()); void d.dismiss(); });
  await typed(page);
  await page.evaluate(() => location.reload());
  await expect.poll(() => seen).toEqual(["beforeunload"]);
  await kept(page);
  await page.getByTestId("cfg-band").getByRole("button", { name: "Discard" }).click();
  await page.reload();
  await field(page).waitFor();
  expect(seen).toEqual(["beforeunload"]);
});

test("within the tab nothing is asked, and after Discard or a value set back nothing either", async ({ page }) => {
  await typed(page);
  await page.getByRole("navigation", { name: "Jump to" }).getByRole("link", { name: "Secrets" }).click();
  await expect(page).toHaveURL(/el=config\/secrets/);
  await expect(question(page)).toBeHidden();
  await expect(field(page)).toHaveValue("debug");
  await field(page).selectOption("info");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await page.getByRole("link", { name: "Settings and secrets" }).click();
  await field(page).selectOption("debug");
  await page.getByTestId("cfg-band").getByRole("button", { name: "Discard" }).click();
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await expect(question(page)).toBeHidden();
});

test("once the values are in an approved job, leaving asks nothing", async ({ page }) => {
  await typed(page);
  await page.getByTestId("cfg-band").getByRole("button", { name: "Apply" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.getByTestId("cfg-band")).toContainText("Being applied");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await expect(question(page)).toBeHidden();
});

test("a preview that was only closed still asks; going to its job does not", async ({ page }) => {
  await typed(page);
  await page.getByTestId("cfg-band").getByRole("button", { name: "Apply" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await asked(page);
  await stay(page).click();
  await page.getByTestId("cfg-band").getByRole("link", { name: "Open the job" }).click();
  await expect(page).toHaveURL(/#\/jobs\/job-config-1$/);
  await expect(question(page)).toBeHidden();
});

// The server's real answer to Apply: the job already waits for approval and holds the values.
test("a job that waits for approval holds the values; a change after it is asked about again", async ({ page }) => {
  await typed(page);
  await page.route("**/api/workloads/mqtt-broker/settings", (r) => r.fulfill({ json: configJob("awaiting_approval") }));
  await page.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { events: [], job: configJob("awaiting_approval") } }));
  await page.getByTestId("cfg-band").getByRole("button", { name: "Apply" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByTestId("cfg-band")).toContainText("Waits for approval");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker$/);
  await expect(question(page)).toBeHidden();
  await page.getByRole("link", { name: "Settings and secrets" }).click();
  await field(page).selectOption("debug");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(question(page)).toBeVisible();
});

test("what Zorec drafted counts, and only a person may drop it", async ({ page }) => {
  await mock(page);
  await page.goto(TAB);
  await field(page).waitFor();
  expect(await page.evaluate(() => window.page!.invoke("config/settings/log_level", "set", "debug"))).toEqual({ ok: true });
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await asked(page);
  const dropped = await page.evaluate(() => window.page!.invoke("leave/go", "press"));
  expect(dropped.ok).toBe(false);
  await expect(question(page)).toBeVisible();
});

test("on a phone of 390 px, with the keyboard alone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await typed(page);
  await page.getByRole("navigation", { name: "Quick navigation" }).getByRole("link").first().focus();
  await page.keyboard.press("Enter");
  await asked(page);
  for (const button of [stay(page), leaveIt(page)]) {
    const box = (await button.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(box.height).toBeGreaterThanOrEqual(24);
  }
  await page.keyboard.press("Enter"); // the focus is on Stay
  await kept(page);
  await page.getByRole("navigation", { name: "Quick navigation" }).getByRole("link").first().focus();
  await page.keyboard.press("Enter");
  await asked(page);
  await page.keyboard.press("Tab");
  await expect(leaveIt(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).not.toHaveURL(/tab=config/);
});

/** The address changes a moment before the page hears of it; here that moment is one second. */
async function slowArrival(page: Page) {
  await page.addInitScript(() => addEventListener("hashchange", (event) => {
    if (!event.isTrusted || !(window as { slow?: boolean }).slow) return;
    event.stopImmediatePropagation();
    (window as { held?: boolean }).held = true;
    setTimeout(() => dispatchEvent(new HashChangeEvent("hashchange")), 1000);
  }, { capture: true }));
}

test("what was left behind is dropped at once, also when the page is slow to move", async ({ page }) => {
  await slowArrival(page);
  await typed(page);
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: /^Jobs/ }).click();
  await page.evaluate(() => { (window as { slow?: boolean }).slow = true; });
  await leaveIt(page).click();
  await expect(page).toHaveURL(/#\/jobs$/);
  await page.goto(TAB);
  await expect(field(page)).toHaveValue("info");
});

test("after leaving, a reload right away asks nothing", async ({ page }) => {
  const asks: string[] = [];
  page.on("dialog", (d) => { asks.push(d.type()); void d.accept(); });
  await slowArrival(page);
  await typed(page);
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: /^Jobs/ }).click();
  await page.evaluate(() => { (window as { slow?: boolean }).slow = true; });
  await leaveIt(page).click();
  await expect(page).toHaveURL(/#\/jobs$/);
  await page.reload();
  expect(asks).toEqual([]);
});

test("typed again on the page before it has moved on, leaving asks again", async ({ page }) => {
  await slowArrival(page);
  await typed(page);
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: /^Jobs/ }).click();
  await page.evaluate(() => { (window as { slow?: boolean }).slow = true; });
  await leaveIt(page).click();
  // The address has changed and the page has not heard of it: only now does the delay end.
  await page.waitForFunction(() => (window as { held?: boolean }).held);
  await page.evaluate(() => { (window as { slow?: boolean }).slow = false; });
  await page.goto(TAB);
  await field(page).selectOption("debug");
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: /^Jobs/ }).click();
  await asked(page);
});
