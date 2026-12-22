import { expect, test } from "@playwright/test";
import { violations } from "../pages";
import { find, invoke, open } from "./parts";

test("it comes with the first change, counts, discards, and saving stops at the preview", async ({ page }) => {
  await open(page);
  const band = page.getByRole("region", { name: "Unsaved changes" });
  await expect(band).toHaveCount(0);
  expect(await find(page, "unsaved")).toBeUndefined();
  await page.getByRole("textbox", { name: "User name", exact: true }).fill("shed");
  await expect(band).toContainText("1 change, not saved");
  await page.getByRole("spinbutton", { name: "Port", exact: true }).fill("1884");
  await expect(band).toContainText("2 changes, not saved");
  await expect(band).toBeInViewport({ ratio: 1 });
  expect(await invoke(page, "unsaved/save", "press")).toEqual({ ok: true, waits: "confirmation" });
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await band.getByRole("button", { name: "Discard" }).click();
  await expect(band).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "User name", exact: true })).toHaveValue("mqtt");
});

for (const colorScheme of ["light", "dark"] as const)
  test(`no accessibility violations on a phone (${colorScheme})`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    await open(page);
    await page.getByRole("textbox", { name: "User name", exact: true }).fill("shed");
    const save = page.getByRole("button", { name: "Put forward as a job" });
    await expect(save).toBeInViewport({ ratio: 1 });
    expect((await save.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    expect(await violations(page)).toEqual([]);
  });
