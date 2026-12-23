import { expect, test } from "@playwright/test";
import type { Review } from "../src/shop/types";

test.use({ serviceWorkers: "block" });

const step = (n: number, name: Review["steps"][number]["name"], state: Review["steps"][number]["state"], findings: Review["steps"][number]["findings"] = []) =>
  ({ n, name, state, findings, started_at: null, ended_at: null });
const review = (over: Partial<Review> = {}): Review => ({
  id: "ai:1.7.0", workload: "ai", kind: "minor", from_version: "1.6.0", to_version: "1.7.0", images: {}, state: "passed", step: 6, model: "qwen4",
  steps: [step(1, "found", "ok"), step(2, "notes", "ok", [{ text: "Release notes name no manual step.", level: "info" }]), step(3, "function", "ok"),
    step(4, "security", "attention", [{ text: "A new finding of medium level.", level: "attention" }]), step(5, "adapter", "skipped"), step(6, "plan", "ok")],
  probes: [{ kind: "http", target: "/health", ok_running: true, ok_copy: true, detail: "200" }], adapter: null, reasons: [],
  job: "job1", scheduled_for: new Date(Date.now() + 5 * 3600_000).toISOString(), created_at: "", updated_at: "", ...over,
});
const api = (page: import("@playwright/test").Page, r: Review) => page.route("**/api/workloads/ai/reviews/ai%3A1.7.0", (route) => route.fulfill({ json: r }));

test("Zorec's report shows the six steps, the probes and the plan with its buttons", async ({ page }) => {
  const asked: unknown[] = [];
  await api(page, review());
  await page.route("**/api/workloads/ai/reviews/ai%3A1.7.0/plan", (route) => { asked.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); });
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByRole("heading", { name: /Zorec's report/ })).toBeVisible();
  await expect(page.getByTestId("review-step")).toHaveCount(6);
  await expect(page.getByTestId("review-step").nth(3)).toContainText("A new finding of medium level.");
  await expect(page.getByTestId("review-probe")).toHaveCount(1);
  await page.getByRole("button", { name: "Take over now" }).click();
  await expect.poll(() => asked).toEqual([{ action: "now" }]);
});

test("a held review is resumed by a person", async ({ page }) => {
  await api(page, review({ state: "waits", reasons: [{ text: "You held the takeover.", kind: "held" }], scheduled_for: null }));
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByRole("button", { name: "Take over now" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Move" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve the takeover" })).toHaveCount(0);
});

test("other reasons of a waiting review wait for an administrator", async ({ page }) => {
  await api(page, review({ state: "waits", reasons: [{ text: "It may reach more than the running version.", kind: "wider_rights" }], scheduled_for: null }));
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByText("It may reach more than the running version.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve the takeover" })).toBeVisible();
});

test("a review that adapted the adapter shows the change as a diff", async ({ page }) => {
  await api(page, review({ adapter: { version: "1.0+zorec.1", pending: "p", diff: ["+ PORT=8081", "- PORT=8080"], drafts: 1 } }));
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByTestId("adapter-diff")).toContainText("+ PORT=8081");
});

test("a cancelled review of a version still offered is started again", async ({ page }) => {
  const asked: string[] = [];
  await api(page, review({ state: "cancelled", job: null, scheduled_for: null }));
  await page.route("**/api/workloads/ai/updates", (route) => route.fulfill({ json: { cancelled: [{ review: "ai:1.7.0", version: "1.7.0" }] } }));
  await page.route("**/api/workloads/ai/reviews?*", (route) => { asked.push(new URL(route.request().url()).searchParams.get("review")!); return route.fulfill({ json: { job: "job2" } }); });
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByTestId("review-cancelled")).toContainText("Zorec does not review it again by itself.");
  await page.getByRole("button", { name: "Review again" }).click();
  await expect.poll(() => asked).toEqual(["ai:1.7.0"]);
});

test("a cancelled review of a version no longer offered has nothing to start", async ({ page }) => {
  await api(page, review({ state: "cancelled", job: null, scheduled_for: null }));
  await page.route("**/api/workloads/ai/updates", (route) => route.fulfill({ json: { cancelled: [] } }));
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByRole("heading", { name: /Zorec's report/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Review again" })).toHaveCount(0);
});

test("the report says what a rule switched on later did", async ({ page }) => {
  await api(page, review({ state: "waits", reasons: [{ text: "Its images have new security findings.", kind: "finding" }], scheduled_for: null,
    note: "olga switched on “Also new major versions”. The review still waits for another reason." }));
  await page.goto("/#/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByText("The review still waits for another reason.")).toBeVisible();
});
