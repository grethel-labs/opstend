// Every element the user guide points at must still exist (see scripts/docs/guide-pages.mjs).
import { expect, test } from "@playwright/test";
import { catalog } from "../scripts/catalog.mjs";
import { openView, views } from "../scripts/docs/guide-pages.mjs";

const german = catalog("de");

test.use({ serviceWorkers: "block" });

for (const [lang, locale] of [["de", "de-DE"], ["en", "en-US"]] as const) {
  test.describe(`user guide (${lang})`, () => {
    test.use({ locale });
    for (const view of views) {
      test(view.id, async ({ page }) => {
        const marks = await openView(page, view, lang, german);
        expect(marks.length).toBe(view.marks.length);
      });
    }
  });
}
