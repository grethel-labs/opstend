import { expect, test } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("an application says that it was ended for lack of memory, and where to look", async ({ page }) => {
  await page.route("**/api/workloads/*", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, ended: { at: 1798470000, host: "linux:nuc-c", name: "nuc-c", limit: false } } });
  });
  await settled(page, "/apps/kuma");
  await expect(page.locator(".banner").filter({ hasText: "because the machine was out of memory" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Look at the memory of nuc-c" })).toBeVisible();
});
