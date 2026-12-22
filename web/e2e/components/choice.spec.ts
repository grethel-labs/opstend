import { expect, test } from "@playwright/test";
import { at, everyPart, find, invoke, open } from "./parts";

const ids = ["choices/chips", "choices/list"];
everyPart("choices", ids, ids);

test("chips: one is chosen, seen without colour, by keyboard and from the index", async ({ page }) => {
  await open(page);
  const chips = page.getByRole("group", { name: "Show" });
  await expect(chips.getByRole("button", { name: "Information" })).toHaveAttribute("aria-pressed", "true");
  await expect(chips.locator("button[aria-pressed=true] .pen-hatch").first()).toBeAttached();
  await expect(chips.locator("button[aria-pressed=false] .pen-hatch")).toHaveCount(0);
  await chips.getByRole("button", { name: "Everything" }).focus();
  await page.keyboard.press("Enter");
  expect(await find(page, "choices/chips")).toMatchObject({ value: "Everything", actions: [{ name: "select", effect: "look" }] });
  for (const chip of await chips.getByRole("button").all()) expect((await chip.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  expect(await invoke(page, "choices/chips", "select", "Information")).toEqual({ ok: true });
  await expect(chips.getByRole("button", { name: "Information" })).toHaveAttribute("aria-pressed", "true");
});

test("a list: arrows move, the sentence of each is there, what is off stays off", async ({ page }) => {
  await open(page);
  const list = page.getByRole("radiogroup", { name: "How much is written" });
  await expect(list).toHaveAccessibleDescription("It can be changed at any time.");
  await list.getByRole("radio", { name: /Information/ }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(list.getByRole("radio", { name: /Everything/ })).toBeChecked();
  await expect(list.getByText("Fills the disk quickly.")).toBeVisible();
  await expect(list.getByRole("radio", { name: /Nothing/ })).toBeDisabled();
  expect(await invoke(page, "choices/list", "select", "off")).toMatchObject({ ok: false });
  expect((await at(page, "choices/list").locator("label").first().boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
});
