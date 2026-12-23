import { expect, test, type Page } from "@playwright/test";

// A node cut off from the cluster (island mode), simulated on top of the demo.
const since = "2026-12-06T08:00:00+00:00";
const stateFrom = "2026-12-06T07:58:30+00:00";
const island = { since, state_from: stateFrom };

async function cutOff(page: Page, restarts: string[] = []) {
  await page.route("**/api/overview", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, cluster: { ...data.cluster, island } } });
  });
  await page.route("**/api/island", (route) => route.fulfill({
    json: {
      active: true, ...island, until: null, waiting: 3, rules_known: true, kill_switch: false, restarts: true, backups: false, dropped: 0,
      node: { id: "node-far", name: "far" },
      apps: [{ id: "kuma", name: "Uptime Kuma", checks: ["healthy", "unhealthy"], backups: [] }],
      journal: [
        { seq: 3, at: "2026-12-06T08:03:00+00:00", kind: "restart", text: "Restarted Uptime Kuma.", workload: "kuma", by: "" },
        { seq: 2, at: "2026-12-06T08:02:00+00:00", kind: "check_failed", text: "Uptime Kuma failed its check 3 times in a row: HTTP 503", workload: "kuma", count: 3 },
        { seq: 1, at: since, kind: "entered", text: "Cut off from the cluster. OpsTend acts only for this machine." },
      ],
      history: [],
    },
  }));
  await page.route("**/api/island/apps/*/restart", (route) => {
    restarts.push(route.request().url());
    return route.fulfill({ json: { done: true, redeployed: false } });
  });
}

// The installed app's service worker would answer instead of the simulated node.
test.use({ serviceWorkers: "block" });

// The page keeps asking for /api/overview while a test ends. A handler of cutOff that is
// still waiting for route.fetch() then fails with "Test ended" and the error lands on the
// next test of the worker. Waiting for the handlers, and ignoring what they throw, ends them first.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("a cut-off node says so on every page and links to its journal", async ({ page }) => {
  await cutOff(page);
  await page.goto("/");
  const banner = page.getByTestId("island-banner");
  await expect(banner).toContainText("Cut off from the cluster since");
  await expect(banner).toContainText("OpsTend acts only for this machine, within your automation rules.");
  await page.goto("/#/apps");
  await expect(banner).toBeVisible();
  await banner.getByRole("link", { name: "Journal" }).click();
  await expect(page.getByRole("heading", { name: "Cut off from the cluster" })).toBeVisible();
  await expect(page.getByText("Restarted Uptime Kuma.")).toBeVisible();
  await expect(page.getByText("Uptime Kuma failed its check 3 times in a row: HTTP 503")).toBeVisible();
  await expect(page.getByText("Last check failed")).toBeVisible();
});

test("actions that need the cluster are disabled with the reason", async ({ page }) => {
  await cutOff(page);
  await page.goto("/");
  await expect(page.getByTestId("island-banner")).toBeVisible();
  const approve = page.getByRole("button", { name: /Approve …/ }).first();
  await expect(approve).toBeDisabled();
  await expect(approve).toHaveAttribute("title", /needs the cluster/);
  await page.goto("/#/apps/kuma");
  await expect(page.getByTestId("island-actions")).toContainText("this needs the cluster");
  const actions = page.getByRole("group", { name: /needs the cluster/ });
  await expect(actions.getByRole("button", { name: "Restart", exact: true })).toBeDisabled();
  await actions.getByText("More", { exact: true }).click();
  await expect(actions.getByRole("button", { name: "Remove" })).toBeDisabled();
  await page.goto("/#/settings");
  await expect(page.getByRole("checkbox").first()).toBeDisabled();
});

test("an operator restarts an application of this machine, and it is recorded", async ({ page }) => {
  const restarts: string[] = [];
  await cutOff(page, restarts);
  await page.goto("/#/island");
  await page.getByRole("button", { name: "Restart on this machine" }).click();
  await expect(page.getByText("Done. It is recorded in the journal.")).toBeVisible();
  expect(restarts).toHaveLength(1);
  expect(restarts[0]).toContain("/api/island/apps/kuma/restart");
});

test("the sign-in page and a machine managed from elsewhere show the notice too", async ({ page }) => {
  await page.route("**/api/session", (route) => route.fulfill({
    json: { user: null, setup: false, joining: false, needs_code: true, node: { name: "far", address: "10.0.0.9" }, demo: false, version: "1.0.0", island },
  }));
  await page.goto("/");
  await expect(page.getByTestId("island-banner")).toContainText("Cut off from the cluster since");
  await expect(page.getByTestId("island-banner").getByRole("link")).toHaveCount(0);
  await page.unroute("**/api/session");
  await page.route("**/api/session", (route) => route.fulfill({
    json: { user: null, setup: false, joining: false, managed_by: ["https://10.0.0.2:8443"], node: { name: "far", address: "10.0.0.9" }, demo: false, version: "1.0.0", island },
  }));
  await page.reload();
  await expect(page.getByTestId("island-banner")).toBeVisible();
  await expect(page.getByText("sudo opstend island")).toBeVisible();
  await expect(page.getByRole("link", { name: "https://10.0.0.2:8443" })).toHaveAttribute("href", "https://10.0.0.2:8443");
});
