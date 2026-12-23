import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";

// Adding software, sources and the system's services: what waits is on top, a drawing shows
// what flows, what is changed is saved at the lower edge, and every control has a name.

test.use({ serviceWorkers: "block" });

const named = async (page: Page, path: string) => {
  await settled(page, path);
  const entries = await page.evaluate(async () => { await window.page!.ready(); return window.page!.index(); });
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(entries.filter((e) => !e.name)).toEqual([]);
  return entries.map((e) => e.id);
};

test("adding software draws the way from the project to the approval", async ({ page }) => {
  const ids = await named(page, "/apps/new");
  expect(ids).toEqual(expect.arrayContaining(["new/from/repo", "new/from/build", "new/from/rules", "new/builds"]));
  await expect(page.locator(".flow")).toHaveAttribute("aria-label", /you approve/);
});

test("the sources are saved at the lower edge, only when something changed", async ({ page }) => {
  await named(page, "/apps/sources");
  await expect(page.locator(".saveband")).toHaveCount(0);
  await page.getByTestId("source-follow").first().getByRole("checkbox").click();
  await expect(page.locator(".saveband")).toContainText("Save sources");
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.locator(".saveband")).toHaveCount(0);
});

test("the system page draws what provides each place", async ({ page }) => {
  const ids = await named(page, "/apps/system");
  expect(ids).toEqual(expect.arrayContaining(["slots", "vulnerability"]));
  await expect(page.locator('[data-el="slots"] .flow')).toHaveAttribute("aria-label", /places/);
  await expect(page.locator('[data-el="vulnerability"] .flow')).toHaveAttribute("aria-label", /scan asks/);
});

test("comparing software names every result's controls", async ({ page }) => {
  await named(page, "/apps/add?tab=compare");
  await page.getByLabel("Search the catalog").fill("Paperless");
  await page.getByLabel("Search the catalog").press("Enter");
  await expect(page.getByRole("link", { name: "Open in catalog" })).toBeVisible();
});

test("a gone host shows where the application goes, and the choice is saved below", async ({ page }) => {
  await page.route("**/api/workloads/kuma/recovery", (route) => route.fulfill({ json: {
    policy: "ask", keeps_data: true, warning: "", host_gone: true,
    backups: [{ id: "b1", created_at: "2026-01-02T03:04:00Z", tested: true }], hosts: [{ id: "h2", name: "second-box" }],
  } }));
  await settled(page, "/apps/kuma");
  const card = page.locator('[data-el="apps/kuma/recovery"]');
  const name = (await page.locator("main h1").innerText()).trim();
  await expect(card.locator(".flow")).toHaveAttribute("aria-label", new RegExp(`^${name} moves from .+ to second-box`)); // its name, not its id
  await expect(card.getByRole("button", { name: "Start it there" })).toBeVisible();
  await expect(card.getByRole("button", { name: "Save" })).toHaveCount(0);
  await card.locator('select[name="recovery-policy"]').selectOption("off");
  await expect(card.getByRole("button", { name: "Save" })).toBeVisible();
});

test("Enter sends the project, as the button does", async ({ page }) => {
  // Answered here: nothing is built on the demo the other tests share.
  await page.route("**/api/adapter-builds", (route) => route.request().method() === "POST"
    ? route.fulfill({ status: 409, json: { detail: "Nothing is built here." } })
    : route.fulfill({ json: { model: { available: true, label: "A model", local: true, reason: "" }, builds: [] } }));
  await settled(page, "/apps/new");
  await page.locator('input[name="repo"]').fill("https://github.com/owner/repo");
  await page.locator('input[name="repo"]').press("Enter");
  await expect(page.getByText("Nothing is built here.")).toBeVisible();
});

test("when every build waits at the top, the list below says so", async ({ page }) => {
  const waiting = { id: "b1", name: "Station", adapter_id: "station", state: "needs-input", attempts: 1, max_attempts: 3, updated_at: "2026-01-02T03:04:00Z", adapter_status: null };
  await page.route("**/api/adapter-builds", (route) => route.fulfill({ json: { model: { available: true, label: "A model", local: true, reason: "" }, builds: [waiting] } }));
  await settled(page, "/apps/new");
  await expect(page.locator('[data-el="new/builds"]')).toContainText("The builds that wait for you are at the top.");
});
