import { expect, test } from "@playwright/test";

// A self-update restarts the service: the web app says so beforehand, waits while the
// server is gone, and loads itself anew when it answers again, still signed in.

// The installed app's service worker would answer instead of the simulated server.
test.use({ serviceWorkers: "block" });

// The app keeps asking the API; a route handler still waiting for route.fetch() when a test
// ends would fail with "Test ended" on the next test of the worker. The routes go first.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("the update banner shows when the server announces an update, and the page reconnects by itself", async ({ page }) => {
  // The server announces the restart over the live stream, a few seconds ahead.
  const at = new Date(Date.now() + 6000).toISOString();
  await page.route("**/api/stream", (route) =>
    route.fulfill({
      headers: { "content-type": "text/event-stream" },
      body: `data: ${JSON.stringify({ type: "restart", version: "9.9.9", at })}\n\n`,
    }),
  );
  // Then the server is away for a moment: its answers fail until it is back.
  let away = 0;
  await page.route("**/api/session", async (route) => {
    if (Date.parse(at) <= Date.now() && away < 2) {
      away++;
      return route.abort("connectionrefused");
    }
    return route.fallback();
  });
  await page.goto("/");
  const notice = page.getByTestId("restart-notice");
  await expect(notice).toContainText(/OpsTend updates to 9\.9\.9 in \d sec\. Jobs that the restart would interrupt wait until after it\. You stay signed in\./);
  await expect(notice).toContainText("OpsTend is restarting with version 9.9.9", { timeout: 10_000 });

  // Back again: the page loads anew and is still signed in, without the notice.
  await page.unroute("**/api/stream");
  await page.waitForEvent("load", { timeout: 15_000 });
  expect(away).toBe(2);
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  await expect(page.getByTestId("restart-notice")).toHaveCount(0);
});

test("a page opened while a restart is announced shows it at once, in minutes and seconds", async ({ page }) => {
  const at = new Date(Date.now() + 300_000).toISOString();
  await page.route("**/api/session", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), restart: { version: "9.9.9", at } } });
  });
  await page.goto("/");
  await expect(page.getByTestId("restart-notice")).toContainText(/OpsTend updates to 9\.9\.9 in (4 min 5\d sec|5 min 0 sec)\./);
});

test("after the countdown, the notice says which jobs OpsTend waits for and until when", async ({ page }) => {
  const at = new Date(Date.now() - 5_000).toISOString();
  const latest = new Date(Date.now() + 1_795_000).toISOString();
  await page.route("**/api/session", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), restart: { version: "9.9.9", at, latest, jobs: 2 } } });
  });
  await page.goto("/");
  await expect(page.getByTestId("restart-notice")).toContainText(
    /OpsTend updates to 9\.9\.9 once 2 running jobs have finished\. If they still run at \d\d:\d\d( [AP]M)?, OpsTend stays on its version\./,
  );
});

test("a restart that is called off takes the notice away, also after a reload, and a later one shows again", async ({ page }) => {
  // The server's state, told over the live stream and to a page that is just opened.
  const later = (seconds: number) => new Date(Date.now() + seconds * 1000).toISOString();
  let now: { version: string; at: string; latest?: string; jobs?: number } | null = { version: "9.9.9", at: later(-5), latest: later(1795), jobs: 1 };
  await page.route("**/api/stream", (route) =>
    route.fulfill({
      headers: { "content-type": "text/event-stream" },
      body: `retry: 300\ndata: ${JSON.stringify({ type: "restart", ...(now ?? { version: null }) })}\n\n`,
    }),
  );
  await page.route("**/api/session", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), restart: now } });
  });
  await page.goto("/");
  const notice = page.getByTestId("restart-notice");
  await expect(notice).toContainText("OpsTend updates to 9.9.9 once 1 running job has finished. If it still runs at");
  now = null;
  await expect(notice).toHaveCount(0, { timeout: 15_000 });
  await page.reload();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  await expect(notice).toHaveCount(0);
  now = { version: "9.9.10", at: later(300) };
  await expect(notice).toContainText("OpsTend updates to 9.9.10 in", { timeout: 15_000 });
});

test("a Zorec answer cut off by a restart is reported as interrupted, and the question kept", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask Zorec" }).click();
  await page.route("**/api/zorec", (route) => route.abort("connectionreset"));
  await page.locator("#zorec-q").fill("Why is Sensors down?");
  await page.keyboard.press("Enter");
  await expect(page.getByText("The answer was interrupted: OpsTend could not be reached")).toBeVisible();
  await expect(page.locator("#zorec-q")).toHaveValue("Why is Sensors down?");
});
