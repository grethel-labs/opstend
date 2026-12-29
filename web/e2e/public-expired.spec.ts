// A certificate that ran out is told as that, not as "valid until" a day gone by.
import { expect, test } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("an expired certificate is not shown as valid", async ({ page }) => {
  await page.route("**/api/publications", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const answer = await route.fetch();
    const body = await answer.json();
    for (const row of body.publications ?? body)
      if (row.status?.certificate_until) row.status.certificate_until = "2020-01-30T10:00:00Z";
    await route.fulfill({ response: answer, json: body });
  });
  await settled(page, "/settings?tab=entry");
  await expect(page.locator(".public-seen").first()).toContainText("Certificate expired on");
  await expect(page.locator(".public-seen").first()).not.toContainText("Certificate valid until");
});
