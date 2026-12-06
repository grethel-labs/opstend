import { expect, test } from "@playwright/test";

// 200 machines with 800 VMs and containers and 50 applications (`opstend demo --scale
// 200`): every page is there within a few seconds, the map included. Measured on a
// laptop: 0.1-1.2 s per page, 1 s for the map with every VM.
//
// "There" means: its heading, and no part of it still loading. Not "the network is
// idle": the demo keeps sending live events, each page loads its data again after
// one, and under load the 500 ms without a request that Playwright waits for may not
// come for half a minute although the page has long been shown.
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
    await expect(page.locator("main").getByTestId("loading")).toHaveCount(0, { timeout: 6000 });
    expect(Date.now() - started, path).toBeLessThan(6000);
  });
}
