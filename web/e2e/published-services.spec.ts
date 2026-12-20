import { expect, test } from "@playwright/test";

// Services that projects publish for OpsTend, found in the sources a person chose, are tiles
// marked "New" among the programs; nothing is installed, taking one makes a draft for sandboxes.
// The demo's sources hold one such service (recipes); the look itself is tested in Python.
test.use({ serviceWorkers: "block" });

test("a found service is a tile marked New, with its facts on the program's page", async ({ page }) => {
  await page.goto("/#/apps");
  const tile = page.locator('[data-testid="program-tile"][data-program="recipes"]');
  await expect(tile.getByText("New", { exact: true })).toBeVisible();
  await expect(tile.getByText("Signature verified")).toBeVisible();
  await expect(tile.getByRole("link", { name: "Install" })).toHaveCount(0);
  await tile.getByRole("link", { name: "Details" }).click();
  const found = page.getByTestId("found-card");
  await expect(found).toContainText("Signature verified");
  await expect(found.getByRole("link", { name: "Read the adapter" })).toHaveAttribute("href", /recipes/);
  await expect(found.getByRole("button", { name: "Try it in a sandbox" })).toBeVisible();
});

test("the sources have a page of their own with what could not be checked and the settings", async ({ page }) => {
  await page.goto("/#/apps");
  await page.getByRole("link", { name: "Manage sources" }).click();
  await expect(page).toHaveURL(/#\/apps\/sources$/);
  await expect(page.getByTestId("catalog-sources").locator("input[type=checkbox]").first()).toBeChecked();
  await expect(page.getByLabel("Organisation or user")).toHaveValue("grethel-labs");
});
