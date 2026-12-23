// Console and screen: elements around one surface, a new target starts closed, and the
// enlarged panel stays above the keyboard of a phone.
import { expect, test } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });

test("the console of one machine does not stay open for the next one", async ({ page }) => {
  await settled(page, "/hosts/linux:nuc-a");
  await page.getByRole("button", { name: "Open console" }).click();
  await expect(page.locator(".console-term")).toBeVisible();
  await page.evaluate(() => { location.hash = "/hosts/linux:nuc-c"; });
  await expect(page.locator("main h1")).toHaveText("nuc-c");
  await expect(page.getByRole("button", { name: "Open console" })).toBeVisible();
  await expect(page.locator(".console-term")).toHaveCount(0);
});

test("the header of a panel keeps its words whole on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await settled(page, "/hosts/linux:nuc-a");
  await page.getByRole("button", { name: "Open console" }).click();
  const state = page.locator(".console-panel header .pill");
  await expect(state).toBeVisible();
  expect((await state.boundingBox())!.height).toBeLessThan(36);
  await expect(page.locator('[data-el="console/surface"]')).toHaveCount(1);
});

test("the enlarged console ends above the keyboard of a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await settled(page, "/hosts/linux:nuc-a");
  await page.getByRole("button", { name: "Open console" }).click();
  await page.getByRole("button", { name: /Enlarge/ }).click();
  // a keyboard of 300 pixels: the visual viewport shrinks, the page does not
  await page.evaluate(() => {
    const view = window.visualViewport!;
    Object.defineProperty(view, "height", { configurable: true, get: () => window.innerHeight - 300 });
    view.dispatchEvent(new Event("resize"));
  });
  await expect.poll(async () => { const box = (await page.locator(".console-panel").boundingBox())!; return Math.round(box.y + box.height); }).toBeLessThanOrEqual(544);
});

test("no black bar shows under the last row of the console", async ({ page }) => {
  await settled(page, "/hosts/linux:nuc-a");
  await page.getByRole("button", { name: "Open console" }).click();
  await expect(page.locator(".xterm-viewport")).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
});
