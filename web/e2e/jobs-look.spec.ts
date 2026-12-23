import { expect, test } from "@playwright/test";
import { settled } from "./pages";

// The pages of jobs as elements: what is in the index, what only a person may do, the way of
// a job and how long a list of 800 takes.

test.use({ serviceWorkers: "block" });

const now = new Date().toISOString();
const job = (id: string, title: string, state = "awaiting_approval") => ({
  id, title, category: "power", target: `guest-${id}`, reason: "", requested_by: "system", state,
  steps: [{ action: "guest.power", params: {}, title: "", state: "pending", effect: `Shut down guest-${id}`, output: {} }],
  fingerprint: `fp-${id}`, approved_by: null, created_at: now, updated_at: now, not_before: null, message: "",
});

const index = (page: import("@playwright/test").Page) => page.evaluate(async () => { await window.page!.ready(); return window.page!.index(); });
const invoke = (page: import("@playwright/test").Page, id: string) =>
  page.evaluate(async (at) => { await window.page!.ready(); return window.page!.invoke(at, "press"); }, id);

test("a job page names every control once and keeps approving for a person", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (request) => { if (request.method() !== "GET") sent.push(request.url()); });
  await page.route("**/api/jobs/a", (route) => route.fulfill({
    json: { job: job("a", "Shut down photos"), events: [{ seq: 1, at: now, actor: "system", action: "job.preview", target: "guest-a", outcome: "ok", detail: {}, job_id: "a" }] },
  }));
  await settled(page, "/jobs/a");
  const entries = await index(page);
  expect(entries.map((e) => e.id)).toEqual([...new Set(entries.map((e) => e.id))]);
  expect(entries.filter((e) => !e.name)).toEqual([]);
  for (const id of ["decide/approve", "decide/reject"])
    expect(await invoke(page, id)).toEqual({ ok: false, reason: "Only you can approve or reject this." });
  expect(sent).toEqual([]);
  await expect(page.locator(".flow .drawn-box")).toHaveCount(4);
  await expect(page.getByTestId("decide")).toContainText("Review the steps.");
});

test("jobs that wait stand on top as notes, and the chips narrow the list", async ({ page }) => {
  const jobs = [job("done", "Patched", "succeeded"), job("wait", "Reboot switch")];
  await page.route("**/api/jobs", (route) => route.fulfill({ json: jobs }));
  await settled(page, "/jobs");
  const rows = page.locator("[data-el='jobs'] li");
  await expect(rows.first()).toContainText("Reboot switch");
  await expect(rows.first().locator(".job.waits")).toBeVisible();
  await page.getByRole("button", { name: "Done 1" }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("Patched");
  await page.getByRole("button", { name: "Failed 0" }).click();
  await expect(page.getByText("No job is here.")).toBeVisible();
});

test("the link of an approval asks a person and nobody else", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.route("**/api/approval-links/tok", (route) => route.fulfill({
    json: { job: { id: "a", title: "Shut down photos", reason: "It is idle.", steps: [{ title: "Shut down", effect: "guest-a" }] }, as: "kim", expires: 4_000_000_000, waiting: true, changed: false },
  }));
  await page.goto("/#/approve/tok");
  await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
  expect(await invoke(page, "change/approve")).toEqual({ ok: false, reason: "Only you can approve or reject this." });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
});

test("a list of 800 jobs stands quickly", async ({ page }) => {
  const jobs = Array.from({ length: 800 }, (_, i) => job(`n${i}`, `Job ${i}`, "succeeded"));
  await page.route("**/api/jobs", (route) => route.fulfill({ json: jobs }));
  const began = Date.now();
  await settled(page, "/jobs");
  await expect(page.locator("[data-el='jobs'] li")).toHaveCount(800);
  expect(Date.now() - began).toBeLessThan(10_000);
  const list = (await index(page)).find((e) => e.id === "jobs")!;
  expect(list.more).toBeGreaterThan(0);
});

test("the time of a job can be set on the field as a draft", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.route("**/api/jobs", (route) => route.fulfill({ json: [job("a", "Shut down photos")] }));
  await page.route("**/api/jobs/waiting", (route) => route.fulfill({
    json: { jobs: [{ id: "a", title: "Shut down photos", target: "guest-a", state: "awaiting_approval", not_before: null, fingerprint: "fp-a", effects: [], can_start: true, why_not: null }], next_window: now, timezone: "Europe/Berlin" },
  }));
  await settled(page, "/jobs");
  await page.getByRole("button", { name: "Run …" }).click();
  const field = page.getByLabel("At a set time").last();
  await expect(field).toBeVisible();
  expect((await field.locator("xpath=..").boundingBox())!.height).toBeGreaterThanOrEqual(44); // the drawn box is the target
  expect(await page.evaluate(async () => { await window.page!.ready(); return window.page!.invoke("start-jobs/at", "set", "2099-01-03T23:30"); })).toEqual({ ok: true });
  await expect(field).toHaveValue("2099-01-03T23:30");
  await expect(page.getByLabel("At a set time").first()).toBeChecked();
});
