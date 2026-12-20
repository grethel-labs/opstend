import { expect, test } from "@playwright/test";
import { shots } from "../scripts/screenshot-shots.mjs";

// The README pictures are taken by scripts/screenshots.mjs from this same list. Walking it
// here, against a demo of its own (some shots change it), shows in the pull request that
// a page or button a shot needs is gone, instead of in the Docs workflow after the merge.
test.use({ baseURL: `http://127.0.0.1:${Number(process.env.E2E_PORT ?? 8091) + 4}` });

for (const [name, path, , action] of shots) {
  test(`README picture "${name}" can still be taken`, async ({ page }) => {
    await page.goto(`/#${path}`);
    await expect(page.locator("main#main")).toBeVisible();
    if (action) await action(page);
  });
}
