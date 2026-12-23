import { expect, test, type Page } from "@playwright/test";
import { at, everyPart, find, invoke, open } from "./parts";

const ids = ["tabs/places/parts", "tabs/places/ground", "tabs/sides/one", "tabs/sides/two", "tabs/sides/three", "tabs/narrow/one", "tabs/narrow/two", "tabs/narrow/three"];
// On a phone the tabs of "narrow" lie behind one button, so no finger can hit them there until it
// is opened. Their size is measured in their own tests below, opened and on a wide screen.
everyPart("tabs", ids, ids.filter((id) => !id.startsWith("tabs/narrow/")));

/** A finger can hit each of the tabs that stand open now. */
async function bigEnough(page: Page) {
  for (const id of ids.filter((i) => i.startsWith("tabs/narrow/"))) {
    const box = (await at(page, id).boundingBox())!;
    expect(Math.min(box.width, box.height), id).toBeGreaterThanOrEqual(43.5);
  }
}

test("tabs that switch in place: arrows, one stop for Tab, a stroke under the chosen one", async ({ page }) => {
  await open(page);
  const tabs = page.getByRole("tablist", { name: "Sides" });
  await expect(tabs.getByRole("tab", { selected: true })).toHaveText("Side one");
  await tabs.getByRole("tab", { name: "Side one" }).focus();
  await page.keyboard.press("ArrowLeft");
  await expect(tabs.getByRole("tab", { name: "Side three" })).toBeFocused();
  await expect(at(page, "tabs/side")).toHaveText("Side three");
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  await expect(at(page, "tabs/side")).toHaveText("Side two");
  await expect(at(page, "tabs/sides/two").locator(".pen path").first()).toBeAttached();
  await expect(at(page, "tabs/sides/one").locator(".pen")).toHaveCount(0);
  expect(await tabs.locator("[tabindex='0']").count()).toBe(1);
  expect(await invoke(page, "tabs/sides/one", "open")).toEqual({ ok: true });
  await expect(at(page, "tabs/side")).toHaveText("Side one");
  expect((await find(page, "tabs/sides/one"))!.value).toBe("chosen");
});

test("tabs with addresses are links", async ({ page }) => {
  await open(page);
  const places = page.getByRole("navigation", { name: "Places" });
  await expect(places.getByRole("link", { name: "Parts" })).toHaveAttribute("aria-current", "page");
  expect(await invoke(page, "tabs/places/ground", "open")).toEqual({ ok: true });
  await expect(page.locator("main.ed h1")).toHaveText("Elements and look: the ground");
});

test("on a phone tabs that ask for it are one choice, with the same elements and the same action", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  const picker = at(page, "tabs/area").locator("xpath=preceding-sibling::*[1]");
  const summary = picker.locator("summary");
  await expect(summary).toHaveText(/Area one/);
  expect((await summary.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await expect(picker.getByRole("tab", { name: "Area two" })).toBeHidden();
  await summary.focus();
  await page.keyboard.press("Enter");
  await expect(picker.getByRole("tab", { name: "Area two" })).toBeVisible();
  await bigEnough(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await picker.getByRole("tab", { name: "Area two" }).click();
  await expect(at(page, "tabs/area")).toHaveText("Area two");
  await expect(summary).toHaveText(/Area two/);
  await expect(picker.getByRole("tab", { name: "Area one" })).toBeHidden(); // chosen: it closes
  expect(await invoke(page, "tabs/narrow/three", "open")).toEqual({ ok: true });
  await expect(summary).toHaveText(/Area three/);
  expect((await find(page, "tabs/narrow/three"))!.value).toBe("chosen");
});

test("on a wide screen the same tabs stand beside each other", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page);
  await expect(page.getByRole("tablist", { name: "Areas" }).getByRole("tab")).toHaveCount(3);
  await expect(page.getByRole("tablist", { name: "Areas" }).getByRole("tab", { name: "Area three" })).toBeVisible();
  await expect(page.locator("summary", { hasText: "Area" })).toHaveCount(0);
  await bigEnough(page);
});
