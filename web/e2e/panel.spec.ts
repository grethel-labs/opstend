import { expect, test } from "@playwright/test";

// The demo's push service (ntfy) brings its own pages (panel v1): what they show comes
// from its read commands, and what they change is a job with the service's own preview.

test("an application's own pages show facts and a table, and a row action previews what the service will do", async ({ page }) => {
  await page.goto("/#/apps/push");
  await page.getByRole("navigation").getByRole("link", { name: "Topics" }).click();
  const topics = page.getByTestId("panel-page-topics");
  await expect(topics.getByText("Messages today")).toBeVisible();
  await expect(topics.getByText("48", { exact: true })).toBeVisible();
  await expect(topics.getByText("50.0 MiB")).toBeVisible();
  const garden = topics.getByRole("row", { name: /garden/ });
  await expect(garden.getByRole("cell", { name: "No", exact: true })).toBeVisible();
  await garden.getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("dialog")).toContainText("Only clients with a token can read garden afterwards.");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/push?tab=topics");
  await expect(page.getByTestId("panel-page-topics").getByRole("row", { name: /garden/ }).getByRole("cell", { name: "Yes", exact: true })).toBeVisible();
});

test("a value the service makes for one look is shown once", async ({ page }) => {
  await page.goto("/#/apps/push?tab=topics");
  await page.getByTestId("panel-page-topics").getByRole("button", { name: "Add a topic" }).click();
  const ask = page.getByRole("dialog");
  await ask.getByLabel("Topic").fill("doors");
  await ask.getByRole("button", { name: "Create preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("Add the topic doors.");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  const result = page.getByTestId("panel-result");
  await result.getByRole("button", { name: "Show once" }).click({ timeout: 20_000 });
  await expect(page.getByTestId("panel-secret").getByTestId("copy-value")).toHaveText(/^tk_/);
  await page.reload();
  await page.getByTestId("panel-result").getByRole("button", { name: "Show once" }).click();
  await expect(page.getByTestId("panel-result")).toContainText("shown already");
});

test("system services lead to the pages their applications bring", async ({ page }) => {
  await page.goto("/#/apps?tab=system");
  await page.getByTestId("slot-page-push-settings").click();
  const settings = page.getByTestId("panel-page-settings");
  await expect(settings.getByLabel("Largest attachment (MB)")).toHaveValue("15");
  await expect(settings.getByRole("link", { name: "Open ntfy" })).toHaveAttribute("href", "https://push.workshop.example/");
});
