import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// The security page names its places and groups findings by them; with them the empty state of
// the devices and the sentence of a refused grant.
test.use({ serviceWorkers: "block" }); // the answers are given here
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const finding = (id: string, target: string, severity: string) => ({ id, target, kind: "vulnerability", severity, title: `Finding ${id}`, detail: "", cve: null, package: null,
  installed: "1", fixed: "2", kev: false, epss: null, exposed: false, recommendation: null, first_seen: "2026-01-01T00:00:00Z", resolved_at: null });
const source = { running: false, incomplete: 0, unreachable_since: null, problem: null, release: null };
const names = { "workload/calm": "Calm app", "workload/hot": "Hot app", "linux:box": "box" };
const answer = (findings: unknown[]) => ({ findings, network: [], resolved: [finding("done", "workload/removed", "low")], names, source });

async function show(page: Page, findings: unknown[], query = "") {
  await page.route("**/api/security", (route) => route.fulfill({ json: answer(findings) }));
  await settled(page, `/security${query}`);
}
const group = (page: Page, target: string) => page.locator(`[data-el="security/findings/list"] details[data-group="${target}"]`);

test("places are called by their names, the raw id stays, and a gone one says so", async ({ page }) => {
  await show(page, [finding("a", "workload/hot", "high"), finding("b", "linux:box", "low")]);
  await expect(group(page, "workload/hot").locator("summary")).toContainText("Hot app");
  await expect(group(page, "workload/hot").locator("summary")).toContainText("workload/hot");
  await expect(group(page, "linux:box")).toHaveAttribute("open", "");
  await expect(page.locator(".security-places")).toContainText("Hot app");
  const fixed = page.locator('[data-el="security/fixed/list"]');
  await expect(fixed).toContainText("No longer exists");
  await expect(fixed).toContainText("workload/removed");
});

test("with many findings only urgent places are open, and a link opens the group of its finding", async ({ page }) => {
  const many = [finding("h", "workload/hot", "high"), ...Array.from({ length: 60 }, (_, i) => finding(`c${i}`, "workload/calm", "low"))];
  await show(page, many);
  await expect(group(page, "workload/hot")).toHaveAttribute("open", "");
  await expect(group(page, "workload/calm")).not.toHaveAttribute("open", "");
  await expect(group(page, "workload/calm").locator("summary")).toContainText("60 Low");
  await group(page, "workload/calm").locator("summary").click();
  await expect(page.getByText("Finding c0", { exact: true })).toBeVisible();
  // An open long group scrolls inside itself.
  const list = group(page, "workload/calm").locator("ul");
  expect(await list.evaluate((e) => e.scrollHeight > e.clientHeight)).toBe(true);
  await group(page, "workload/calm").locator("summary").click();
  await page.goto("/#/security?el=security%2Ffindings%2Flist%2Fc42");
  await expect(group(page, "workload/calm")).toHaveAttribute("open", "");
  await expect(page.getByText("Finding c42", { exact: true })).toBeInViewport();
});

test("on a phone the grouped findings stay within the window", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await show(page, [finding("a", "pve:a-very-long-cluster-name:node:a-very-long-node-name-without-end", "critical")]);
  const out = await sticksOut(page);
  expect(out.overflow, out.out.join("; ")).toBeLessThanOrEqual(0);
});

test("without network devices the tab says so and leads to the sources", async ({ page }) => {
  await page.route("**/api/network", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), devices: [] } });
  });
  await settled(page, "/network/devices");
  await expect(page.getByText("No network devices are known yet.")).toBeVisible();
  await page.getByRole("link", { name: "Add a network source" }).click();
  await expect(page).toHaveURL(/#\/network\/sources$/);
});

test("a refused grant shows the server's sentence alone", async ({ page }) => {
  await page.route("**/api/secrets/access", (route) => route.fulfill({ json: { state: { ready: true }, nodes: [{ node: "node-a", name: "node-a", external: false, applications: [], grants: [] }] } }));
  await page.route("**/api/secrets/grants", (route) => route.fulfill({ status: 422, json: { detail: [{ loc: ["body", "area"], type: "value_error", msg: "An area is made of names, for example shared/backup/." }] } }));
  await page.goto("/#/settings?tab=secrets");
  await page.getByRole("textbox", { name: "Area" }).fill("Not An Area");
  await page.getByRole("button", { name: "Grant" }).click();
  await expect(page.locator('[data-el="secrets/access/why"]')).toContainText("An area is made of names");
  await expect(page.locator('[data-el="secrets/access/why"]')).not.toContainText("area:");
});
