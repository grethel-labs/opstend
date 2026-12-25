// The pages Subscriptions and My subscriptions against the demo server itself, no answers set up by
// the test. Every change is taken back at the end, so the test can run again on the same server.
import { expect, test, type Page } from "@playwright/test";

test.use({ serviceWorkers: "block" });

const tile = (page: Page, id: string) => page.getByTestId(`sub-tile-${id}`);
const panel = (page: Page) => page.getByRole("dialog");

test("an administrator walks the demo's subscriptions: all services, set, reveal, remove, others' entries", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-steps")).toContainText("skipped: Vaultwarden is not connected");
  const total = await page.getByTestId(/^sub-tile-/).count();
  await page.getByRole("button", { name: /^Show \d+ more services$/ }).click();
  // The click does not wait for the page to draw the others.
  await expect.poll(() => page.getByTestId(/^sub-tile-/).count()).toBeGreaterThan(total);
  await expect(page.getByRole("button", { name: /^All · \d+$/ })).toBeVisible();

  // A service of the fleet's own, set for the household and removed again.
  await page.getByRole("searchbox", { name: "Search services" }).fill("Radio Paradise");
  await expect(tile(page, "radio-paradise")).toContainText("added here");
  await tile(page, "radio-paradise").click();
  await panel(page).getByRole("button", { name: "Set for the household" }).click();
  await panel(page).getByLabel("User name").fill("lab-test-user (made up)");
  await panel(page).getByLabel("Password").fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  const holder = panel(page).getByTestId("sub-holder-household");
  await expect(holder).toContainText("User name ✓");
  await expect(holder).toContainText("Password ✓");
  await holder.getByRole("button", { name: "Show User name" }).click();
  await expect(holder.locator("code.secret-value")).toHaveText("lab-test-user (made up)");
  await holder.getByRole("button", { name: "Remove" }).click();
  await panel(page).getByRole("button", { name: "Remove for good" }).click();
  await expect(panel(page)).toContainText("Nobody has an entry for Radio Paradise yet.");
  await panel(page).getByRole("button", { name: "Close" }).click();
  await expect(tile(page, "radio-paradise")).toContainText("not set");

  // A person's entry: the administrator sees that it is there, never its values.
  await page.getByRole("searchbox", { name: "Search services" }).fill("Spotify");
  await tile(page, "spotify").click();
  await expect(panel(page).getByTestId("sub-holder-person:anna")).toContainText("Only anna sees the values on OpsTend's pages.");
  await expect(panel(page).getByTestId("sub-holder-person:anna").getByRole("button")).toHaveCount(0);
});

test("My subscriptions on the demo: one's own entry is set, shown and removed", async ({ page }) => {
  test.setTimeout(60_000);
  await page.goto("/#/subscriptions/mine");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("My subscriptions");
  await expect(page.locator("main")).toContainText("Administrators do not see the values on OpsTend's pages. When an application uses your entry, the value lies with it, and whoever manages it can read it there.");
  await expect(page.getByTestId("sub-no-person")).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Search services" }).fill("Netflix");
  await tile(page, "netflix").click();
  await expect(panel(page)).toContainText("You have no entry for Netflix yet.");
  await panel(page).getByRole("button", { name: "Set for me" }).click();
  await panel(page).getByLabel("Password").fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  const mine = panel(page).getByTestId("sub-holder-person:demo");
  await expect(mine).toContainText("User name missing");
  await expect(mine).toContainText("Password ✓");
  await mine.getByRole("button", { name: "Remove" }).click();
  await panel(page).getByRole("button", { name: "Remove for good" }).click();
  await expect(panel(page)).toContainText("You have no entry for Netflix yet.");
});

test("every part of the page has one id, and a value is shown to a person only", async ({ page }) => {
  let asked = false;
  page.on("request", (request) => { if (request.url().includes("/reveal")) asked = true; });
  await page.goto("/#/subscriptions");
  await page.getByTestId("sub-tile-spotify").click();
  const show = panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Show User name" });
  await expect(show).toBeVisible();
  await page.evaluate(() => window.page!.ready());
  const found = (await page.evaluate(() => window.page!.index())) as { id: string; name: string }[];
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const id = found.find((e) => e.name === "Show User name")!.id;
  const refused = await page.evaluate((id) => window.page!.invoke(id, "press"), id);
  expect(refused.ok).toBe(false);
  expect(asked).toBe(false);
});

test("the state and the button stand at the right of the head, and the chips use the width", async ({ page }) => {
  await page.goto("/#/subscriptions");
  await page.getByTestId("sub-tile-spotify").waitFor();
  const [words, button] = [await page.locator(".sub-head").boundingBox(), await page.getByRole("button", { name: "Add a service" }).boundingBox()];
  expect(button!.x).toBeGreaterThan(words!.x + words!.width);
  const [search, chips, filter] = [await page.getByRole("searchbox", { name: "Search services" }).boundingBox(),
    await page.getByRole("group", { name: "Categories" }).boundingBox(), await page.locator(".sub-filter").boundingBox()];
  expect(chips!.y).toBeGreaterThanOrEqual(search!.y + search!.height);
  expect(chips!.width).toBeGreaterThan(filter!.width - 2);
});

test("a button that cannot be pressed says what is missing", async ({ page }) => {
  await page.goto("/#/subscriptions");
  await page.getByRole("button", { name: "Add a service" }).click();
  await panel(page).getByRole("textbox", { name: "Name", exact: true }).fill("Lab");
  await panel(page).getByRole("textbox", { name: "Id", exact: true }).fill("");
  await expect(panel(page).getByRole("button", { name: "Add", exact: true })).toHaveAttribute("title", "Give it an id.");
  await panel(page).getByRole("button", { name: "Cancel" }).click();
  const connect = page.getByRole("button", { name: "Connect as a job" });
  await expect(connect).toHaveAttribute("title", "Still missing: Client ID, Client secret, Master password");
  await page.getByRole("textbox", { name: "Client ID" }).fill("user.made-up");
  await expect(connect).toHaveAttribute("title", "Still missing: Client secret, Master password");
});
