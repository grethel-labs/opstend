import { expect, test } from "@playwright/test";
import { at, everyPart, find, invoke, open } from "./parts";

const ids = ["tabs/places/parts", "tabs/places/ground", "tabs/sides/one", "tabs/sides/two", "tabs/sides/three"];
everyPart("tabs", ids, ids);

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
