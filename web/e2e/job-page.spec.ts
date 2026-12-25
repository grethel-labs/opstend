import { expect, test } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// The page of a job keeps the lines of a preview and says who worked the job out.
test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const LINES = ["IP sets: +management", "  + management: 10.0.0.0/24", "Rules: 2 added", "Options: policy_in DROP"];
const now = new Date().toISOString();
const job = {
  id: "lines-1", title: "Change the firewall", category: "network", target: "cluster/demo", reason: "", requested_by: "admin",
  state: "awaiting_approval", drafted_by: "zorec",
  steps: [
    { title: LINES.join("\n"), effect: LINES.join("\n"), action: "proxmox.firewall", params: {}, state: "pending" },
    { title: "Second step", effect: LINES.join("\n"), action: "proxmox.firewall", params: {}, state: "pending" },
  ],
  fingerprint: "f", approved_by: null, created_at: now, updated_at: now, not_before: null, message: "",
};

test("the lines of a preview stay apart, and the page says that Zorec prepared the job", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job, events: [] } }));
  await settled(page, "/jobs/lines-1");
  const steps = page.locator(".job-step-what");
  for (const shown of [steps.nth(0).locator("b"), steps.nth(1).locator(".job-step-effect")]) {
    expect(await shown.innerText()).toBe(LINES.join("\n"));
  }
  await expect(page.getByTestId("job-drafted")).toHaveText("Prepared by Zorec");
  expect((await sticksOut(page)).out).toEqual([]);
});

test("a job a person asked for does not claim it", async ({ page }) => {
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: { ...job, drafted_by: "" }, events: [] } }));
  await settled(page, "/jobs/lines-1");
  await expect(page.locator(".job-step-what").first()).toBeVisible();
  await expect(page.getByTestId("job-drafted")).toHaveCount(0);
});
