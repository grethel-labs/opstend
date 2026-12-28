// A rejected installation frees its short name at once, against the demo server itself: the steps of
// issue 547. The same installation can be asked for again, and a draft that stays (not started, its job
// ended) offers Discard on the page of its program. Nothing is ever approved.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

const left = (page: import("@playwright/test").Page, short: string) =>
  page.evaluate(async (s) => ((await (await fetch("/api/workloads")).json()) as { id: string }[]).filter((w) => w.id.startsWith(s)).map((w) => w.id), short);

async function ask(page: import("@playwright/test").Page, short: string) {
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill(short);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: /^(Install|Start the sandbox)$/ }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Decide later" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
}

test("a rejected installation clears its draft: the short name is free again at once", async ({ page }) => {
  const short = `whoami-again-${Date.now() % 100000}`;
  await ask(page, short);
  expect(await left(page, short)).toEqual([`${short}-sbx`]);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("Rejected").first()).toBeVisible();
  await expect.poll(() => left(page, short)).toEqual([]);
  // The same installation again: no "exists already", the hosts are listed, Next works.
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill(short);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(/exists already/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Next" })).toBeEnabled();
});

test("a refused preview shows the refusal, not Loading for ever", async ({ page }) => {
  const short = `whoami-taken-${Date.now() % 100000}`;
  await ask(page, short); // waits for a decision: its name stays taken
  await page.goto("/#/apps/install/whoami");
  await page.reload(); // a new dialog, not the one that asked
  await page.locator('[name="app-id"]').fill(short);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByTestId("preview-refused")).toContainText("already used");
  await expect(page.getByText("Remove or discard it under Sandboxes")).toBeVisible();
  // Leave nothing behind: reject the waiting job.
  await page.goto("/#/jobs");
  await page.getByRole("listitem").filter({ hasText: short }).first().getByRole("link").click();
  await page.getByRole("button", { name: "Reject" }).click();
  await expect.poll(() => left(page, short)).toEqual([]);
});

test("a draft that stays offers Discard next to Open the job; one that waits for approval does not", async ({ page }) => {
  // Not clicked: the demo's seeded drafts are shared with the other tests. The discarding itself is in the unit tests.
  await page.goto("/#/apps/program/speech");
  const waiting = page.getByTestId("instance-row").filter({ hasText: "Speech try" });
  await expect(waiting.getByRole("link", { name: "Open the job" })).toBeVisible();
  await expect(waiting.getByRole("button", { name: "Discard" })).toHaveCount(0);
  const old = page.getByTestId("instance-row").filter({ hasText: "Speech old" });
  await expect(old.getByRole("link", { name: "Open the job" })).toBeVisible();
  await expect(old.getByRole("button", { name: "Discard" })).toBeVisible();
});

test("what the server still had to say about a discard stays until it is closed", async ({ page }) => {
  // Answered here, not by the demo: its drafts are shared, and no server of its own falls silent.
  const note = "Discarded. The server did not answer, so an unfinished virtual machine named vm-old may still be there.";
  await page.route("**/api/workloads/*/discard", (route) => route.fulfill({ json: { discarded: true, note } }));
  await page.goto("/#/apps/program/speech");
  await page.getByTestId("instance-row").filter({ hasText: "Speech old" }).getByRole("button", { name: "Discard" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Discard" }).click();
  await expect(dialog.getByRole("status")).toHaveText(note);
  await expect(dialog.getByRole("button", { name: "Discard" })).toHaveCount(0);
  await dialog.getByRole("button", { name: "Close" }).last().click();
  await expect(dialog).toHaveCount(0);
});
