import { expect, test } from "@playwright/test";

// 200 machines with 800 VMs and containers and 50 applications (`opstend demo --scale
// 200`): every page is there within a few seconds, the map included. Measured on a
// laptop: 0.1-1.2 s per page, 1 s for the map with every VM.
//
// "There" means: its heading, and no part of it still loading. Not "the network is
// idle": the demo keeps sending live events, each page loads its data again up to
// once a second, so the 500 ms without a request that Playwright waits for may not
// come although the page has long been shown.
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

// Live events come in bursts while jobs run. An open page loads each of its data again
// at most once a second, never twice at once, and still follows the changes. The events
// are sent by the test, seven a second as a busy demo does: how many the demo itself
// sends depends on which of its jobs still run.
test.describe("live events", () => {
  // A service worker would answer the stream instead of the test.
  test.use({ serviceWorkers: "block" });

// The start page is also checked: it shows what the navigation counts, from one request.
// The window is longer than the 15 s after which the overview is looked at anyway.
for (const [path, source] of [["/hosts/linux:srv-007", "/api/hosts/linux%3Asrv-007"], ["/", "/api/overview"]])
test(`an open page loads its data at most once a second while events keep coming (${path})`, async ({ page }) => {
  // Each answer carries one event and ends; the page connects again 140 ms later.
  let events = 0;
  await page.route("**/api/stream", (route) => {
    events++;
    return route.fulfill({ contentType: "text/event-stream", body: 'retry: 140\n\ndata: {"type":"tick"}\n\n' });
  });
  await page.goto("/#" + path);
  await page.locator("main h1").first().waitFor();
  const starts = new Map<string, number[]>();
  const running = new Map<string, number>();
  let most = 0;
  const key = (url: string) => {
    const u = new URL(url);
    return u.pathname.startsWith("/api/") && u.pathname !== "/api/stream" ? u.pathname + u.search : null;
  };
  page.on("request", (q) => {
    const k = key(q.url());
    if (!k) return;
    starts.set(k, [...(starts.get(k) ?? []), Date.now()]);
    running.set(k, (running.get(k) ?? 0) + 1);
    most = Math.max(most, running.get(k)!);
  });
  const finished = (q: { url(): string }) => {
    const k = key(q.url());
    if (k) running.set(k, (running.get(k) ?? 1) - 1);
  };
  page.on("requestfinished", finished);
  page.on("requestfailed", finished);
  const seconds = 17;
  events = 0;
  await page.waitForTimeout(seconds * 1000);
  expect(events, "live events keep coming").toBeGreaterThan(2 * seconds);
  expect(most, "never two requests for the same data at once").toBe(1);
  const counts = Object.fromEntries([...starts].map(([k, v]) => [k, v.length]));
  // Requests per second for each data source, kept in the report.
  const rates = Object.entries(counts).map(([k, n]) => `${k}: ${(n / seconds).toFixed(1)}/s`);
  test.info().annotations.push({ type: "requests per second", description: `${events} events; ${rates.join(", ")}` });
  console.log(`${events} events in ${seconds} s; requests per second: ${rates.join(", ")}`);
  expect(counts[source] ?? 0, "the page still follows the changes").toBeGreaterThanOrEqual(3);
  for (const [k, at] of starts)
    for (let i = 1; i < at.length; i++) expect(at[i] - at[i - 1], `${k}: ms between two requests`).toBeGreaterThan(800);
  for (const [k, n] of Object.entries(counts)) expect(n, `${k}: ${n} in ${seconds} s`).toBeLessThanOrEqual(seconds + 1);
});
});
