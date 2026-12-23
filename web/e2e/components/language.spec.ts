import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { settled } from "../pages";

declare const page: NonNullable<Window["page"]>; // in the browser

const german: Record<string, string> = JSON.parse(readFileSync(new URL("../../../src/opstend/locales/de.json", import.meta.url), "utf8"));
const de = (text: string) => german[text];

// What the elements say of themselves goes through the catalogs like every text of the app.
test.use({ locale: "de-DE", serviceWorkers: "block" });

test("refusals and marks speak the language of the person", async ({ page: tab }) => {
  await settled(tab, "/");
  await tab.getByRole("button", { name: de("Approve …") }).first().click();
  await expect(tab.getByRole("dialog")).toBeVisible();
  const reasons = await tab.evaluate(async () => {
    page.mark("job-preview/cancel", "important", "x");
    const reasons = [];
    for (const id of ["job-preview/approve", "not/there"]) {
      const result = await page.invoke(id, "press");
      reasons.push(result.ok || result.reason);
    }
    return reasons;
  });
  expect(reasons).toEqual([de("Only you can approve or reject this."), de("There is no such element on this page.")]);
  await expect(tab.getByRole("button", { name: de("Cancel") })).toHaveAccessibleDescription(`${de("Important")}: x`);
});

test("the words of a choice are not broken in the middle", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=automation");
  const button = tab.locator(`[data-el="automation/areas/restart"] .chips button`).nth(1);
  const [height, line] = await button.evaluate((b) => {
    const range = document.createRange();
    range.selectNodeContents(b.lastChild!); // the words, not the drawn outline behind them
    return [range.getBoundingClientRect().height, parseFloat(getComputedStyle(b).lineHeight)];
  });
  expect(height, await button.innerText()).toBeLessThan(line * 1.6);
});
