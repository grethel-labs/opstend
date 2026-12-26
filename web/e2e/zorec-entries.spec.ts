// The first sheet and the tour stay reachable in Zorec's window (docs/design-look.md, section 9).
import { expect, test } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });

const window_ = (tab: import("@playwright/test").Page) => tab.getByRole("complementary", { name: "Zorec" });

test("Zorec's window opens the sheet", async ({ page }) => {
  await settled(page, "/security");
  await page.keyboard.press("Control+Shift+K");
  await window_(page).getByRole("button", { name: "Your fleet on one sheet" }).click();
  await expect(page).toHaveURL(/#\/sheet$/);
});

test("Zorec's window starts the tour", async ({ page }) => {
  await settled(page, "/security");
  await page.keyboard.press("Control+Shift+K");
  await window_(page).getByRole("button", { name: "Tour with Zorec" }).click();
  await expect(page.getByRole("dialog", { name: "Tour" })).toBeVisible();
  await expect(window_(page)).toHaveCount(0);
});
