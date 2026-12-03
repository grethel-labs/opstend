import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { PAGES, settled, violations } from "./pages";

const LANGUAGES: { code: string; locale: string }[] = JSON.parse(readFileSync(new URL("../src/languages.json", import.meta.url), "utf8"));

/** How far the page scrolls sideways, and visible elements that stick out of the screen
 * (some engines clip them instead of scrolling; tables scroll inside their own box). */
async function sticksOut(page: Page) {
  return page.evaluate(() => {
    const width = window.innerWidth;
    const out: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>("body *")) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height || box.right <= width + 1) continue;
      let scrolls = false;
      for (let up = el.parentElement; up && !scrolls; up = up.parentElement) {
        scrolls = /(auto|scroll)/.test(getComputedStyle(up).overflowX);
      }
      if (!scrolls && el.children.length === 0) out.push(`${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 40)}" ends at ${Math.round(box.right)} px`);
    }
    return { overflow: document.documentElement.scrollWidth - width, out };
  });
}

test("phone layout uses the tab bar and has no horizontal scroll", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("navigation", { name: "Quick navigation" })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await page.getByRole("navigation", { name: "Quick navigation" }).getByRole("link", { name: "Network" }).click();
  await expect(page.getByRole("heading", { name: "Network", exact: true })).toBeVisible();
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
    const { overflow, out } = await sticksOut(page);
    expect(overflow, `${path} scrolls sideways`).toBeLessThanOrEqual(1);
    expect(out, `${path} has parts outside the screen`).toEqual([]);
    expect(await violations(page), path).toEqual([]);
  });
}

// Other languages: French, Italian and Spanish texts are often longer than English ones.
for (const { code: lang, locale } of LANGUAGES.filter((l) => l.code !== "en")) {
  test.describe(`in ${lang}`, () => {
    test.use({ locale });
    for (const path of PAGES) {
      test(`${path} fits the phone in ${lang}`, async ({ page }) => {
        await settled(page, path);
        expect(await page.evaluate(() => document.documentElement.lang)).toBe(lang);
        const { overflow, out } = await sticksOut(page);
        expect(overflow, `${path} scrolls sideways in ${lang}`).toBeLessThanOrEqual(1);
        expect(out, `${path} has parts outside the screen in ${lang}`).toEqual([]);
      });
    }
  });
}
