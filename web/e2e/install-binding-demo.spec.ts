// Installing the demo's media library with the household's key of the film database, against the demo
// server itself: the preview and the installation take the binding. The test rejects the job (never
// approves it), so nothing is installed. A rejected installation keeps its draft under the short
// name, so each run takes a name of its own. Made-up lab values only.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

test("the demo installs with the household's entry: the binding reaches the job, which is rejected; nothing is installed", async ({ page }) => {
  const short = `media-check-${Date.now() % 100000}`;
  await page.goto("/#/apps/install/media-library");
  await expect(page.locator('[name="install-bind-tmdb"]')).toHaveValue("household");
  await expect(page.getByLabel("Key of the film database")).toHaveCount(0);
  await page.locator('[name="app-id"]').fill(short);
  await page.locator('[name="setting-admin_email"]').fill("lab@example.invalid");
  await page.getByLabel("Password of the mail account").fill("made-up-lab-password");
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/workloads") && r.method() === "POST");
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByTestId("install-bindings-summary")).toHaveText("The Movie Database (TMDB): the household's entry");
  await page.getByRole("button", { name: /^(Install|Start the sandbox)$/ }).click();
  expect((await sent).postDataJSON().subscriptions).toEqual({ tmdb: "household" });
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Approve and run" })).toBeVisible();
  await dialog.getByRole("link", { name: "Decide later" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("Rejected").first()).toBeVisible();
  // Not installed: what is left is the draft of the rejected job, nothing that runs.
  const left = await page.evaluate(async (s) => ((await (await fetch("/api/workloads")).json()) as { id: string; state: string }[])
    .filter((w) => w.id.startsWith(s)).map((w) => w.state), short);
  expect(left.every((state) => state === "draft")).toBe(true);
});
