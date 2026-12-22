import { expect, test } from "@playwright/test";
import { at, everyPart, find, open } from "./parts";

declare const page: NonNullable<Window["page"]>; // in the browser
everyPart("lists", ["lists/short", "lists/short/100", "lists/none", "lists/guests", "lists/guests/111"], []);

test("a list and a table know their rows from the data and are drawn as such", async ({ page: tab }) => {
  await open(tab);
  await expect(tab.getByRole("list", { name: "Machines" }).getByRole("listitem")).toHaveCount(3);
  expect(await tab.evaluate(() => page.index({ under: "lists/guests" }).filter((e) => e.kind === "row").length)).toBe(12);
  expect((await find(tab, "lists/none"))!.state).toBe("empty");
  await expect(at(tab, "lists/none")).toHaveText("Nothing here yet.");
  await expect(tab.getByRole("table").getByRole("columnheader")).toHaveText(["Name", "Host", "Memory"]);
  await at(tab, "lists/short/100").scrollIntoViewIfNeeded();
  await expect(at(tab, "lists/short/100").locator(".pen path").first()).toBeAttached();
});

test("on a phone each row of a table is a card with the names of its columns", async ({ page: tab }) => {
  await tab.setViewportSize({ width: 390, height: 844 });
  await open(tab);
  const row = at(tab, "lists/guests/100");
  expect(await at(tab, "lists/guests").evaluate((n) => n.scrollWidth - n.clientWidth)).toBeLessThanOrEqual(1);
  expect(await row.locator("td").nth(1).evaluate((td) => getComputedStyle(td, "::before").content)).toBe('"Host"');
  const [a, b] = [await row.locator("td").nth(0).boundingBox(), await row.locator("td").nth(1).boundingBox()];
  expect(b!.y).toBeGreaterThan(a!.y);
});
