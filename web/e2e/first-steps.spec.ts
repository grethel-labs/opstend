import { expect, test } from "@playwright/test";

// The first-steps card on Operations: its steps come from the API, each one links to the
// page that does it, and hiding it lasts across reloads (per account).

test("the first steps card shows, links to its pages and stays hidden after a reload", async ({ page, request }) => {
  const session = await (await request.get("/api/session")).json();
  const headers = { "x-csrf-token": session.csrf };
  await request.put("/api/first-steps", { data: { dismissed: false }, headers });
  try {
    await page.goto("/");
    const card = page.locator("section", { has: page.getByRole("heading", { name: "First steps" }) });
    await expect(card).toBeVisible();
    await expect(card).toContainText(/Done: \d of 8/);
    const steps = card.locator("[data-step]");
    await expect(steps).toHaveCount(8);
    for (const state of await steps.evaluateAll((els) => els.map((el) => el.getAttribute("data-state")))) {
      expect(["done", "open", "failing"]).toContain(state);
    }

    await card.locator('[data-step="offsite"]').click();
    await expect(page).toHaveURL(/#\/settings\?tab=offsite/);
    await expect(page.getByRole("tab", { name: "Off-site", selected: true })).toBeVisible();

    await page.goto("/");
    await card.locator('[data-step="window"]').click();
    await expect(page.getByText("Maintenance window", { exact: true })).toBeVisible();

    await page.goto("/");
    await card.getByRole("button", { name: "Hide" }).click();
    await expect(card).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Pending decisions" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "First steps" })).toHaveCount(0);
  } finally {
    await request.put("/api/first-steps", { data: { dismissed: false }, headers });
  }
});
