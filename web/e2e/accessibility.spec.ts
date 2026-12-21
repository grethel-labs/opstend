import { expect, test } from "@playwright/test";
import { config } from "./config-fixtures";
import { PAGES, settled, violations } from "./pages";

for (const lang of ["de", "en"] as const) {
  test.describe(`accessibility (${lang})`, () => {
    test.use({ locale: lang === "de" ? "de-DE" : "en-US" });
    for (const path of PAGES) {
      test(`${path} has no accessibility violations`, async ({ page }) => {
        await settled(page, path);
        expect(await violations(page), path).toEqual([]);
      });
    }
  });
}

test.describe("accessibility (dark)", () => {
  test.use({ locale: "de-DE", colorScheme: "dark" });
  for (const path of PAGES) {
    test(`${path} has no accessibility violations in the dark`, async ({ page }) => {
      await settled(page, path);
      await expect(page.locator("html")).not.toHaveAttribute("data-theme", "light");
      expect(await violations(page), path).toEqual([]);
    });
  }
});

// The tab Settings and secrets, with the answer of its endpoint in the contract's shape and a
// change marked, so that the band and a marked row are checked too.
for (const [lang, scheme] of [["de", "light"], ["en", "light"], ["de", "dark"]] as const) {
  test.describe(`accessibility of Settings and secrets (${lang}, ${scheme})`, () => {
    test.use({ serviceWorkers: "block", locale: lang === "de" ? "de-DE" : "en-US", colorScheme: scheme });
    test("the tab has no accessibility violations", async ({ page }) => {
      await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: config }));
      await settled(page, "/apps/mqtt-broker?tab=config");
      await page.locator('[name="cfg-log_level"]').selectOption("debug");
      await expect(page.getByTestId("cfg-band")).toBeVisible();
      expect(await violations(page)).toEqual([]);
    });
  });
}
