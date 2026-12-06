import { expect, test, type Page } from "@playwright/test";
import { PAGES, settled, sticksOut } from "./pages";

// Long text without a space – a health check address, an image reference, a detail
// string from a real system – breaks inside the word on a 375 px screen instead of
// making the page wider (seen on real machines with an incident like the one below).
// Runs in a plain 375 px window: phone emulation zooms out instead and hides the overflow.
const LONG_URL = `http://192.0.2.10:8080/healthz?probe=${"0123456789abcdef".repeat(12)}`.slice(0, 200);

// The app's service worker would answer API requests itself, past the routes below.
test.use({ serviceWorkers: "block" });

// The app keeps asking the API; an answer still on its way when a test ends would be
// read after Playwright disposed of it. The routes go first, and with them that answer.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

/** Adds the long address to every text the API sends that a page shows as text. */
const TEXT_KEYS = new Set(["detail", "reason", "description", "summary", "error", "message", "title", "name", "note", "hint", "problem", "text", "label"]);
function stretch(value: unknown, key = ""): unknown {
  if (Array.isArray(value)) return value.map((v) => stretch(v, key));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, stretch(v, k)]));
  return typeof value === "string" && value && TEXT_KEYS.has(key) ? `${value} ${LONG_URL}` : value;
}

async function fits(page: Page, what: string) {
  const { scrollWidth, innerWidth } = await page.evaluate(() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth }));
  expect(innerWidth).toBe(375);
  expect(scrollWidth, `${what} scrolls sideways`).toBeLessThanOrEqual(innerWidth);
  expect((await sticksOut(page)).out, `${what} has parts outside the screen`).toEqual([]);
}

test("an incident with a 200-character address keeps Operations inside the screen", async ({ page }) => {
  expect(LONG_URL).toHaveLength(200);
  await page.route("**/api/overview", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const now = new Date().toISOString();
    const job = {
      id: "long-text", title: `Restart the probe at ${LONG_URL}`, category: "service", target: LONG_URL, reason: `Health check ${LONG_URL} failed`,
      requested_by: "zorec", state: "awaiting_approval", steps: [{ title: `Call ${LONG_URL}`, effect: "", state: "pending" }],
      fingerprint: "", approved_by: null, created_at: now, updated_at: now, not_before: null, message: "",
    };
    data.incidents.unshift({ id: "long-url", target: `service/${LONG_URL}`, title: `Health check fails: ${LONG_URL}`,
      detail: `GET ${LONG_URL} answered 503 three times`, severity: "high", state: "open", job_id: "long-text" });
    data.unhealthy.unshift({ ...data.unhealthy[0], id: "long-url-service", name: LONG_URL, detail: LONG_URL, health: "failed", workload_id: null });
    data.decisions.unshift(job);
    data.working.unshift({ ...job, id: "long-text-running", state: "running" });
    data.insights.unshift({ id: "long-insight", code: "long", severity: "high", title: LONG_URL, detail: LONG_URL, objects: [], tags: [],
      fix: { summary: `Fix ${LONG_URL}`, action: "noop" } });
    data.activity.unshift({ seq: 1e9, at: now, actor: LONG_URL, action: "job.done", target: LONG_URL, job_id: null, outcome: "failed", detail: { title: LONG_URL } });
    data.sites.unshift({ name: LONG_URL, hosts: 1, ok: 1, workloads: 0, stale: 0 });
    await route.fulfill({ response, json: data });
  });
  await settled(page, "/");
  await expect(page.getByText(`Health check fails: ${LONG_URL}`)).toBeVisible();
  await fits(page, "Operations");
  // The decision opened for approval shows the same text in a dialog.
  await page.getByRole("button", { name: "Approve …" }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await fits(page, "The approval dialog");
});

for (const path of PAGES) {
  test(`${path} keeps long texts inside the screen`, async ({ page }) => {
    await page.route(/\/api\/(?!stream|i18n|session)/, async (route) => {
      const response = await route.fetch();
      if (!(response.headers()["content-type"] ?? "").includes("json")) return route.fulfill({ response });
      return route.fulfill({ response, json: stretch(await response.json()) });
    });
    await settled(page, path);
    await fits(page, path);
  });
}
