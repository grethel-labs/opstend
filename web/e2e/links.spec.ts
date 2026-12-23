import { expect, test, type Page } from "@playwright/test";

// A link to one element (`&el=<id>`) on the test page of the demo's base components.
declare const page: NonNullable<Window["page"]>; // in the browser

const at = (tab: Page, id: string) => tab.locator(`[data-el="${id}"]`);
const ready = (tab: Page) => tab.evaluate(() => page.ready());

test("the link scrolls to the element and marks it; leaving takes the mark away", async ({ page: tab }) => {
  await tab.goto("/#/demo/parts?el=settings/names");
  const element = at(tab, "settings/names");
  await expect(element).toHaveAttribute("data-mark", "important");
  await expect(element).toBeInViewport();
  await tab.goto("/#/jobs");
  await tab.goto("/#/demo/parts");
  await ready(tab);
  await expect(element).not.toHaveAttribute("data-mark");
});

test("another link on the same page moves the mark", async ({ page: tab }) => {
  await tab.goto("/#/demo/parts?el=settings/names");
  await expect(at(tab, "settings/names")).toHaveAttribute("data-mark", "important");
  await tab.goto("/#/demo/parts?el=fields/user");
  await expect(at(tab, "fields/user")).toHaveAttribute("data-mark", "important");
  await expect(at(tab, "settings/names")).not.toHaveAttribute("data-mark");
});

test("an unknown id does nothing", async ({ page: tab }) => {
  const errors: string[] = [];
  tab.on("pageerror", (e) => errors.push(e.message));
  await tab.goto("/#/demo/parts?el=no/such/element");
  await tab.locator("main.ed").waitFor();
  await ready(tab);
  await tab.waitForTimeout(500);
  await expect(tab.locator("[data-mark]")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a link to a secret marks it and shows nothing of its value", async ({ page: tab }) => {
  await tab.goto("/#/demo/parts?el=settings/password");
  await expect(at(tab, "settings/password")).toHaveAttribute("data-mark", "important");
  const entry = await tab.evaluate(() => page.find("settings/password"));
  expect(entry!.value).toBeUndefined();
});
