import { expect, test } from "@playwright/test";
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
