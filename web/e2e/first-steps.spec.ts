import { expect, test } from "@playwright/test";

// The first steps on the sheet: they come from the API, each one links to the page that
// does it, and "do not offer at the start again" lasts across reloads (per account).
// Operations only says that steps are open.

test("the first steps show, link to their pages and are not offered again after a reload", async ({ page, request }) => {
  const session = await (await request.get("/api/session")).json();
  const headers = { "x-csrf-token": session.csrf };
  await request.put("/api/first-steps", { data: { dismissed: false }, headers });
  try {
    await page.goto("/");
    await page.getByRole("link", { name: "Show them on one sheet" }).click();
    await expect(page).toHaveURL(/#\/sheet$/);
    const card = page.locator('[data-el="sheet/first-steps"]');
    await expect(card.getByRole("heading", { name: "First steps" })).toBeVisible();
    await expect(card).toBeVisible();
    await expect(card).toContainText(/Done: \d of 8/);
    const steps = card.locator("[data-step]");
    await expect(steps).toHaveCount(8);
    for (const state of await steps.evaluateAll((els) => els.map((el) => el.getAttribute("data-state")))) {
      expect(["done", "open", "failing"]).toContain(state);
    }

    await card.locator('[data-step="offsite"]').click();
    await expect(page).toHaveURL(/#\/settings\?tab=storage/);
    await expect(page.getByRole("tab", { name: "Storage", selected: true })).toBeVisible();

    await page.goto("/#/sheet");
    await card.locator('[data-step="window"]').click();
    await expect(page.getByText("Maintenance window", { exact: true })).toBeVisible();

    await page.goto("/#/sheet");
    await page.getByRole("button", { name: "Do not offer at the start again" }).click();
    await page.getByRole("button", { name: "Do not offer it" }).click();
    await expect(page.getByText("no longer offered at the start")).toBeVisible();
    await page.reload();
    await expect(page.getByText("no longer offered at the start")).toBeVisible();
    // the sheet keeps the steps, Operations no longer points to them
    await expect(card).toBeVisible();
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Pending decisions" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Show them on one sheet" })).toHaveCount(0);
  } finally {
    await request.put("/api/first-steps", { data: { dismissed: false }, headers });
  }
});
