// The tab Settings and secrets against the demo server itself, no answers set up by the test:
// the demo's application "media-library" carries every kind of row. One change is walked to the end:
// Apply, the job's dialog, approval, the band until the job is done, the new value on the page.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

const row = (page: import("@playwright/test").Page, name: string) => page.getByTestId(`cfg-row-${name}`);

test("the demo's application shows all four kinds of values and a change goes through its job to the end", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/#/apps/media-library");
  await page.getByRole("link", { name: "Settings and secrets" }).click();
  for (const heading of ["Settings", "Secrets", "Subscription credentials", "Connected services", "Where it lies", "History"]) {
    await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
  }
  await expect(row(page, "theme")).toHaveClass(/fixed/);
  await expect(page.getByTestId("cfg-needs")).not.toBeEmpty();
  await expect(row(page, "admin_password")).toContainText("••••••••");

  // Reveal of a generated secret, recorded by the server.
  await row(page, "admin_password").getByRole("button", { name: "Show" }).click();
  await expect(row(page, "admin_password").locator(".secret-value")).not.toBeEmpty();
  await row(page, "admin_password").getByRole("button", { name: "Hide" }).click();

  const before = await page.locator('[name="cfg-language"]').inputValue();
  const next = before === "fr" ? "de" : "fr"; // never the default "en": that one is not stored as a change
  await page.locator('[name="cfg-language"]').selectOption(next);
  await expect(page.getByTestId("cfg-changes")).toContainText(`${before}`);
  await page.getByTestId("cfg-band").getByRole("button", { name: "Apply" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Approve and run" })).toBeVisible();
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/media-library\?tab=config/);
  await expect(page.getByTestId("cfg-band")).toContainText("Applied", { timeout: 60_000 });
  await expect(page.locator('[name="cfg-language"]')).toHaveValue(next);
  await expect(row(page, "language")).not.toHaveAttribute("data-changed", "true");
});
