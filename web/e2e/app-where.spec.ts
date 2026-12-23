import { expect, test } from "@playwright/test";
import { settled } from "./pages";

// Where an application runs, when the list of guests still knows a container on a second
// host: one that was recovered from a gone host, or moved away from it.

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("a container left on another host is drawn there, not in the application's host", async ({ page }) => {
  await page.route("**/api/workloads/kuma", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const own = json.guests[0];
    json.guests.push({ ...own, id: "left-behind", host_id: "linux:second-box" });
    await route.fulfill({ response, json });
  });
  await page.route("**/api/hosts", async (route) => {
    const response = await route.fetch();
    const hosts = await response.json();
    await route.fulfill({ response, json: [...hosts, { ...hosts[0], id: "linux:second-box", name: "second-box" }] });
  });
  await settled(page, "/apps/kuma");
  const boxes = page.getByTestId("app-where").locator(".hostbox");
  await expect(boxes).toHaveCount(2);
  await expect(boxes.first().locator(".hostbox-inside > *")).toHaveCount(1);
  await expect(boxes.last()).toContainText("second-box");
  await expect(boxes.last()).toHaveAttribute("aria-label", /old copy/);
  await page.evaluate(() => window.page!.ready());
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
});
