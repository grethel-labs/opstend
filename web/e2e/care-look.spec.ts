import { expect, test, type Locator, type Page } from "@playwright/test";
import { settled } from "./pages";

// Security, Updates and Island on a wide screen (design-look.md section 16).
test.use({ serviceWorkers: "block" }); // the answer of the security page is given here

const finding = { id: "f1", target: "linux:box", kind: "package", severity: "high", title: "A finding", detail: "", cve: null, package: null,
  installed: "1", fixed: "2", kev: false, epss: null, exposed: false, recommendation: null, first_seen: "2026-01-01T00:00:00Z", resolved_at: null };
/** One of each list, also what the demo has none of: the coverage of the running release. */
const answer = {
  findings: [finding], network: [], resolved: [{ ...finding, id: "f2", resolved_at: "2026-01-02T00:00:00Z" }],
  source: { running: false, incomplete: 0, unreachable_since: null, problem: null,
    release: { versions: [{ version: "1.0.0", evidence: "verified", nodes: ["box"], components: 1, reason: null, mismatched: [] }], services: [] } },
};
const box = async (at: Locator) => (await at.boundingBox())!;
const right = async (at: Locator) => { const b = await box(at); return b.x + b.width; };

/** What stands on the right in the head of a page is beside its words, not below them. */
async function beside(page: Page, action: Locator) {
  const [words, other] = [await box(page.locator(".care-head > div:first-child")), await box(action)];
  expect(other.x).toBeGreaterThanOrEqual(words.x + words.width);
  expect(other.y).toBeLessThan(words.y + words.height);
}

/** In every row of a list, what stands at the end of its first line ends where the row ends. */
async function atTheEdge(page: Page, list: string) {
  const rows = page.locator(`[data-el^="${list}/"].line`);
  await expect(rows.first()).toBeVisible();
  for (const row of await rows.all()) {
    const state = row.locator(".row.between > :last-child").first();
    expect(Math.abs((await right(row)) - (await right(state))), await row.innerText()).toBeLessThan(2);
  }
}

test("on the security page the scan stands beside the heading, and states at the right edge", async ({ page }) => {
  await page.route("**/api/security", (route) => route.fulfill({ json: answer }));
  await settled(page, "/security");
  await beside(page, page.getByRole("button", { name: "Scan now" }));
  for (const list of ["security/findings/list", "security/fixed/list", "security/coverage/list"]) await atTheEdge(page, list);
});

test("on the updates page the next window stands beside the heading, and kinds at the right edge", async ({ page }) => {
  await settled(page, "/updates");
  await beside(page, page.locator('[data-el="updates/next-window"]'));
  await atTheEdge(page, "updates/available/list");
});

test("on the island page the state stands beside the heading", async ({ page }) => {
  await settled(page, "/island");
  await beside(page, page.locator(".care-head > :last-child"));
});
