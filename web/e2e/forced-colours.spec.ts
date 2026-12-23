import { expect, test } from "@playwright/test";
import { settled } from "./pages";

// In forced colours (high contrast in Windows) the pen draws nothing and the system chooses the
// colours. What is a box, a button or a field must still have an edge one can see.
test.skip(({ browserName }) => browserName === "webkit", "WebKit has no forced colours");

for (const path of ["/", "/settings?tab=notifications", "/apps/mqtt-broker?tab=config"])
  test(`${path} keeps its edges`, async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
    await settled(page, path);
    await expect(page.locator(".pen")).toHaveCount(0);
    const bare = await page.evaluate(() => {
      const paper = getComputedStyle(document.body).backgroundColor;
      return [...document.querySelectorAll("main :is(.card, .btn:not(.ghost), input.field, select.field)")]
        .filter((el) => el.checkVisibility())
        // A field in a box takes its edge from the box: the box is what has to have one.
        .filter((el) => { const s = getComputedStyle(el.matches(".fbox > .field") ? el.parentElement! : el); return parseFloat(s.borderTopWidth) < 1 || s.borderTopStyle === "none" || s.borderTopColor === paper; })
        .map((el) => `${el.className} ${el.textContent!.trim().slice(0, 30)}`);
    });
    expect(bare).toEqual([]);
  });
