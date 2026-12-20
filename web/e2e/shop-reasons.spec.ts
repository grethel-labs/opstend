import { expect, test } from "@playwright/test";

// The seam between the shop page and the API: the band on a tile shows the reason the API
// gives with the update (Instance.update.reasons), read from a demo of its own that no other
// test has changed (project "fresh").
test("an update that failed says why on its tile", async ({ page }) => {
  await page.goto("/#/apps");
  const band = page.locator('[data-testid="program-tile"][data-program="demo-ntfy"]').getByTestId("update-band");
  await expect(band).toHaveAttribute("data-state", "failed");
  await expect(band.locator(".band-detail")).toHaveText("The trial on a copy did not pass its checks.");
});
