// The installation of an application that takes a credential from a subscription: the demo's media
// library binds the key of the film database (tmdb). The list of subscriptions and the answer of the
// installation are set up here; the adapter and the preview are the demo server's own.
import { expect, test, type Page } from "@playwright/test";
import type { Subscriptions } from "../src/subscriptions/model";
import { all } from "./subscriptions-fixtures";

test.use({ serviceWorkers: "block" });

// A page still loads while its test ends; the answers set up here must not outlive it.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const INSTALL = "/#/apps/install/media-library";
type Sent = { preview: Record<string, unknown>[]; install: Record<string, unknown>[] };

async function mock(page: Page, subs: Subscriptions | { status: number }, fail?: { status: number; detail: string }): Promise<Sent> {
  const sent: Sent = { preview: [], install: [] };
  await page.route("**/api/subscriptions", (r) => ("status" in subs ? r.fulfill({ status: subs.status, json: { detail: "Something went wrong" } }) : r.fulfill({ json: subs })));
  await page.route("**/api/workloads/preview", async (r) => { sent.preview.push(r.request().postDataJSON()); await r.continue(); });
  await page.route("**/api/workloads", async (r) => {
    if (r.request().method() !== "POST") return r.continue();
    sent.install.push(r.request().postDataJSON());
    if (fail) return r.fulfill({ status: fail.status, json: { detail: fail.detail } });
    return r.fulfill({ status: 500, json: { detail: "the test stops here" } });
  });
  return sent;
}

async function fillRequired(page: Page) {
  await page.locator('[name="app-id"]').fill("media-check");
  await page.locator('[name="setting-admin_email"]').fill("lab@example.invalid");
  await page.getByLabel("Password of the mail account").fill("made-up-lab-password");
}

async function toCheck(page: Page) {
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('[aria-current="step"]')).toHaveText(/^Step 3 of /);
}

test("the household's entry is the default; the key is not typed, and it goes as the binding", async ({ page }) => {
  const sent = await mock(page, all(), { status: 503, detail: "The password manager cannot be read right now." });
  await page.goto(INSTALL);
  const block = page.getByTestId("install-bind-tmdb");
  await expect(block).toContainText("The Movie Database (TMDB)");
  await expect(page.locator('[name="install-bind-tmdb"]')).toHaveValue("household");
  await expect(block).toContainText("The value lies in OpenBao.");
  await expect(page.getByLabel("Key of the film database")).toHaveCount(0);
  await fillRequired(page);
  await toCheck(page);
  await expect(page.getByTestId("install-bindings-summary")).toHaveText("The Movie Database (TMDB): the household's entry");
  const last = sent.preview.at(-1)!;
  expect(last.subscriptions).toEqual({ tmdb: "household" });
  expect(Object.keys(last.secrets as object)).not.toContain("tmdb_key");
  await page.getByRole("button", { name: /^(Install|Start the sandbox)$/ }).click();
  await expect(page.getByRole("dialog")).toContainText("The password manager cannot be read right now. Nothing was installed.");
  expect(sent.install).toHaveLength(1);
  expect(sent.install[0].subscriptions).toEqual({ tmdb: "household" });
  expect(Object.keys(sent.install[0].secrets as object)).not.toContain("tmdb_key");
});

test("Type it instead shows the field; the typed key goes with the binding typed, and going back drops it", async ({ page }) => {
  const sent = await mock(page, all(), { status: 422, detail: "Key of the film database: the value comes from the subscription; choose Type it instead to set it here." });
  await page.goto(INSTALL);
  await page.locator('[name="install-bind-tmdb"]').selectOption("typed");
  await page.getByLabel("Key of the film database").fill("made-up-lab-key (not real)");
  await fillRequired(page);
  await toCheck(page);
  await expect(page.getByTestId("install-bindings-summary")).toHaveText("The Movie Database (TMDB): typed in");
  await page.getByRole("button", { name: /^(Install|Start the sandbox)$/ }).click();
  await expect(page.getByRole("dialog")).toContainText("Nothing was installed.");
  expect(sent.install[0].subscriptions).toEqual({ tmdb: "typed" });
  expect((sent.install[0].secrets as Record<string, string>).tmdb_key).toBe("made-up-lab-key (not real)");
  // Back to the household's entry: the typed key is no longer sent.
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Back" }).click();
  await page.getByRole("button", { name: "Back" }).click();
  await page.locator('[name="install-bind-tmdb"]').selectOption("household");
  await expect(page.getByLabel("Key of the film database")).toHaveCount(0);
  await toCheck(page);
  expect(Object.keys(sent.preview.at(-1)!.secrets as object)).not.toContain("tmdb_key");
});

test("without an entry of the household the key is typed in, and the household is offered as having none", async ({ page }) => {
  const subs = all();
  subs.services = subs.services.map((s) => (s.id === "tmdb" ? { ...s, holders: [] } : s));
  await mock(page, subs);
  await page.goto(INSTALL);
  await expect(page.locator('[name="install-bind-tmdb"]')).toHaveValue("typed");
  await expect(page.getByLabel("Key of the film database")).toBeVisible();
  await expect(page.locator('[name="install-bind-tmdb"] option[value="household"]')).toBeDisabled();
  await expect(page.locator('[name="install-bind-tmdb"] option[value="household"]')).toHaveText("The household's entry (no entry yet)");
});

test("an administrator choosing another person's entry is told that the person sees it", async ({ page }) => {
  const subs = all();
  subs.services = subs.services.map((s) => (s.id === "tmdb" ? { ...s, holders: [...s.holders, { holder: "person:anna", found_in: "openbao-person", filled: { api_key: true }, changed_at: new Date().toISOString(), mine: false }] } : s));
  await mock(page, subs);
  await page.goto(INSTALL);
  await page.locator('[name="install-bind-tmdb"]').selectOption("person:anna");
  await expect(page.getByTestId("install-bind-note-tmdb")).toHaveText("The application gets the value of anna; anna sees this under My subscriptions.");
});

test("when the subscriptions cannot be read, the values are typed in and no binding is sent", async ({ page }) => {
  const sent = await mock(page, { status: 500 });
  await page.goto(INSTALL);
  await expect(page.getByTestId("install-bindings-error")).toContainText("The subscriptions cannot be read now");
  await expect(page.getByTestId("install-bindings")).toHaveCount(0);
  await expect(page.getByLabel("Key of the film database")).toBeVisible();
  await fillRequired(page);
  await page.getByRole("button", { name: "Next" }).click();
  await expect.poll(() => sent.preview.length).toBeGreaterThan(0);
  expect(sent.preview.at(-1)!).not.toHaveProperty("subscriptions");
});
