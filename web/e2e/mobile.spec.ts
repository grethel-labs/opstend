import { expect, test } from "@playwright/test";
import { PAGES, settled, violations } from "./pages";

test("phone layout uses the tab bar and has no horizontal scroll", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("navigation", { name: "Schnellnavigation" })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await page.getByRole("navigation", { name: "Schnellnavigation" }).getByRole("link", { name: "Netz" }).click();
  await expect(page.getByRole("heading", { name: "Netzwerk", exact: true })).toBeVisible();
});

test("the app is installable as a PWA", async ({ page }) => {
  await page.goto("/");
  const manifest = await page.evaluate(async () => (await fetch("/manifest.webmanifest")).json());
  expect(manifest.display).toBe("standalone");
  expect(manifest.icons.length).toBeGreaterThanOrEqual(2);
  const sw = await page.evaluate(async () => (await navigator.serviceWorker.getRegistration())?.active?.scriptURL ?? null);
  expect(sw === null || sw.endsWith("/sw.js")).toBeTruthy();
});

for (const path of PAGES) {
  test(`${path} fits the phone and has no accessibility violations`, async ({ page }) => {
    await settled(page, path);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, `${path} scrolls sideways`).toBeLessThanOrEqual(1);
    expect(await violations(page), path).toEqual([]);
  });
}

// French, Italian and Spanish texts are often longer than German or English ones.
for (const lang of ["fr", "it", "es"]) {
  test.describe(`in ${lang}`, () => {
    test.use({ locale: { fr: "fr-FR", it: "it-IT", es: "es-ES" }[lang] });
    for (const path of PAGES) {
      test(`${path} fits the phone in ${lang}`, async ({ page }) => {
        await settled(page, path);
        expect(await page.evaluate(() => document.documentElement.lang)).toBe(lang);
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        expect(overflow, `${path} scrolls sideways in ${lang}`).toBeLessThanOrEqual(1);
      });
    }
  });
}
