import { expect, test } from "@playwright/test";

// 200 machines with 800 VMs and containers and 50 applications (`opstend demo --scale
// 200`): every page is there quickly, the map included.
//
// "There" means: its heading, and no part of it still loading. Not "the network is
// idle": the demo keeps sending live events, each page loads its data again up to
// once a second, so the 500 ms without a request that Playwright waits for may not
// come although the page has long been shown.
//
// How quick is measured as work, not as waiting: the time the browser's main thread
// spends on the page (scripts, layout, painting; CDP `Performance.getMetrics`,
// `TaskDuration`) from the start of the navigation until the page is there. A busy
// runner stretches the wall time of a page several times over (6.9 s once against
// 1.9 s alone, #513) but hardly the work. A page that becomes slow (work that grows
// with the square of the machines, a render per event) does show up in it. Wall
// time only guards against a page that never arrives.
// Seconds of main-thread work each page may take. Measured alone: 0.01-0.1 s for most
// pages, 0.2 s for the map and 0.5 s with the physical and network layers (the usual
// count is in each test's report). About ten times that, never less than 0.5 s, so a
// slow runner does not trip it but a page whose work grew by an order of magnitude does.
const PAGES: [string, number][] = [
  ["/", 0.5], ["/infra", 0.5], ["/hosts/linux:srv-007", 0.5], ["/apps", 0.5], ["/apps/app-07", 0.5],
  ["/security", 1], ["/updates", 0.5], ["/jobs", 0.5], ["/network", 0.5], ["/cluster", 0.5],
  ["/network/topology", 2], ["/network/topology?layers=physical,network", 4],
];
const NEVER_ARRIVES = 30_000;

for (const [path, limit] of PAGES) {
  test(`${path} is quick with 200 machines`, async ({ page }) => {
    await page.goto("/");
    await page.locator("main h1").first().waitFor();
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Performance.enable");
    const busy = async () => {
      const { metrics } = await cdp.send("Performance.getMetrics");
      return metrics.find((m) => m.name === "TaskDuration")!.value;
    };
    const before = await busy();
    await page.goto(`/#${path}`);
    await page.locator("main h1").first().waitFor();
    if (path.startsWith("/network/topology")) await page.locator("main svg[aria-label]").first().waitFor();
    await expect(page.locator("main").getByTestId("loading")).toHaveCount(0, { timeout: NEVER_ARRIVES });
    const work = (await busy()) - before;
    test.info().annotations.push({ type: "main-thread work", description: `${work.toFixed(2)} s` });
    console.log(`${path}: ${work.toFixed(2)} s of main-thread work`);
    expect(work, `${path}: seconds of main-thread work`).toBeLessThan(limit);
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
  // When the page starts a request is read on its own clock, the one it spaces them by:
  // this process hears of requests later, and on a busy machine two at once.
  await page.addInitScript(() => {
    const started: [string, number][] = ((window as unknown as { started: [string, number][] }).started = []);
    const fetch = window.fetch;
    window.fetch = (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input, location.href);
      started.push([url.pathname + url.search, Date.now()]);
      return fetch(input, init);
    };
  });
  await page.goto("/#" + path);
  await page.locator("main h1").first().waitFor();
  const running = new Map<string, number>();
  let most = 0;
  const key = (url: string) => {
    const u = new URL(url);
    return u.pathname.startsWith("/api/") && u.pathname !== "/api/stream" ? u.pathname + u.search : null;
  };
  page.on("request", (q) => {
    const k = key(q.url());
    if (!k) return;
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
  const since = await page.evaluate(() => Date.now());
  await page.waitForTimeout(seconds * 1000);
  const { started, until } = await page.evaluate(() => ({ started: (window as unknown as { started: [string, number][] }).started, until: Date.now() }));
  // At least `seconds`; a busy machine ends the wait late, and the page goes on meanwhile.
  const lasted = (until - since) / 1000;
  const starts = new Map<string, number[]>();
  for (const [k, at] of started)
    if (at >= since && k.startsWith("/api/") && k !== "/api/stream") starts.set(k, [...(starts.get(k) ?? []), at]);
  expect(events, "live events keep coming").toBeGreaterThan(2 * seconds);
  expect(most, "never two requests for the same data at once").toBe(1);
  const counts = Object.fromEntries([...starts].map(([k, v]) => [k, v.length]));
  // Requests per second for each data source, kept in the report.
  const rates = Object.entries(counts).map(([k, n]) => `${k}: ${(n / lasted).toFixed(1)}/s`);
  test.info().annotations.push({ type: "requests per second", description: `${events} events; ${rates.join(", ")}` });
  console.log(`${events} events in ${lasted.toFixed(1)} s; requests per second: ${rates.join(", ")}`);
  expect(counts[source] ?? 0, "the page still follows the changes").toBeGreaterThanOrEqual(3);
  for (const [k, at] of starts)
    for (let i = 1; i < at.length; i++) expect(at[i] - at[i - 1], `${k}: ms between two requests`).toBeGreaterThan(800);
  for (const [k, n] of Object.entries(counts)) expect(n, `${k}: ${n} in ${lasted.toFixed(1)} s`).toBeLessThanOrEqual(Math.floor(lasted) + 1);
});
});
