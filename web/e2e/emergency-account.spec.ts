import { expect, test } from "@playwright/test";

// The demo stores no accounts, so the list is simulated: one emergency account, one ordinary one.
const accounts = [
  { id: "anna", name: "Anna", role: "admin", second_factor: false, created_at: null, source: "local", emergency: true },
  { id: "bert", name: "Bert", role: "admin", second_factor: false, created_at: "2026-02-01T10:00:00+00:00", source: "local", emergency: false },
];

test.use({ serviceWorkers: "block" });

test.beforeEach(async ({ page }) => {
  await page.route("**/api/users", (route) => (route.request().method() === "GET" ? route.fulfill({ json: accounts }) : route.fallback()));
});

test("the emergency account is labelled, explained and cannot be removed or demoted", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  const anna = page.getByRole("listitem").filter({ hasText: "Anna" });
  const bert = page.getByRole("listitem").filter({ hasText: "Bert" });
  await expect(anna).toContainText("Emergency account");
  await expect(bert).not.toContainText("Emergency account");
  await expect(page.getByTestId("emergency-note")).toContainText("sudo opstend emergency-reset");
  // Nothing to remove for it; the ordinary account can still be removed.
  await expect(anna.getByRole("button", { name: "Remove" })).toHaveCount(0);
  await expect(bert.getByRole("button", { name: "Remove" })).toHaveCount(1);
  // Its role is fixed and says why; the other administrator can take over the mark.
  await anna.getByRole("button", { name: "Change" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator('select[name="new-user-role"]')).toBeDisabled();
  await expect(dialog).toContainText("stays an administrator");
  await expect(dialog.locator('input[name="make-emergency"]')).toHaveCount(0);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await bert.getByRole("button", { name: "Change" }).click();
  await expect(dialog.locator('select[name="new-user-role"]')).toBeEnabled();
  await expect(dialog.locator('input[name="make-emergency"]')).toBeVisible();
});

test("handing the emergency account over sends the choice", async ({ page }) => {
  const sent: unknown[] = [];
  await page.route("**/api/users/bert", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { ...accounts[1], emergency: true } });
  });
  await page.goto("/#/settings?tab=users");
  await page.getByRole("listitem").filter({ hasText: "Bert" }).getByRole("button", { name: "Change" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator('input[name="make-emergency"]').check();
  await dialog.locator('input[name="admin-password"]').fill("the demo asks for none");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0]).toMatchObject({ role: "admin", emergency: true });
});

test.describe("in German", () => {
  test.use({ locale: "de-DE" });
  test("the label and the sentence on the account page are translated", async ({ page }) => {
    await page.goto("/#/settings?tab=users");
    const anna = page.getByRole("listitem").filter({ hasText: "Anna" });
    await expect(anna).toContainText("Notfallkonto");
    await expect(page.getByTestId("emergency-note")).toContainText("sudo opstend emergency-reset");
    await expect(page.getByTestId("emergency-note")).toContainText("Passwort verloren");
  });
});
