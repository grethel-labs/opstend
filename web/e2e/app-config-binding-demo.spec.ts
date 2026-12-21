// A binding on the demo server itself, no answers set up by the test: media-library takes the key of
// the film database from the household (#533). "Type it instead" goes up to the job; the test rejects
// that job (never approves it), so nothing changes, no job is left waiting and it can run again.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

test("the demo's bound key says whose entry it is; Type it instead reaches the job's preview", async ({ page }) => {
  await page.goto("/#/apps/media-library?tab=config");
  const row = page.getByTestId("cfg-row-tmdb_key");
  await expect(row).toContainText("the household's entry · found in OpenBao");
  await page.locator('[name="cfg-bind-tmdb"]').selectOption("typed");
  await page.locator('[name="cfg-tmdb_key"]').fill("made-up-lab-key (not real)");
  await expect(page.getByTestId("cfg-changes")).toContainText("typed in instead of the household's entry");
  await page.getByRole("button", { name: "Apply" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Approve and run" })).toBeVisible();
  await dialog.getByRole("link", { name: "Decide later" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("Rejected").first()).toBeVisible();
  await page.goto("/#/apps/media-library?tab=config");
  await expect(row).toContainText("the household's entry · found in OpenBao");
  await expect(page.locator('[name="cfg-bind-tmdb"]')).toBeEnabled();
});
