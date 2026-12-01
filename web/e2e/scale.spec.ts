import { expect, test } from "@playwright/test";

// 200 machines with 800 VMs and containers and 50 applications (`opstend demo --scale
// 200`): every page is there within a few seconds, the map included. Measured on a
// laptop: 0.1-1.2 s per page, 1 s for the map with every VM.
const PAGES = [
  "/", "/infra", "/hosts/linux:srv-007", "/apps", "/apps/app-07", "/security", "/updates",
  "/jobs", "/network", "/cluster", "/network/topology",
  "/network/topology?layers=physical,network",
];

for (const path of PAGES) {
  test(`${path} is quick with 200 machines`, async ({ page }) => {
    await page.goto("/");
    await page.locator("main h1").first().waitFor();
    const started = Date.now();
    await page.goto(`/#${path}`);
    await page.locator("main h1").first().waitFor();
    if (path.startsWith("/network/topology")) await page.locator("main svg[aria-label]").first().waitFor();
    await page.waitForLoadState("networkidle");
    expect(Date.now() - started, path).toBeLessThan(6000);
  });
}
