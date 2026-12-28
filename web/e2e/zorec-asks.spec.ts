// A call that only asks or tests: a person's press sends it at once, Zorec's opens a
// confirmation and sends nothing until a person says yes (issue #776).
import { expect, test, type Page } from "@playwright/test";
import { catalog } from "../scripts/catalog.mjs";
import { settled } from "./pages";

declare const page: NonNullable<Window["page"]>; // in the browser

test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const sends = (tab: Page, path: string) => {
  const sent: string[] = [];
  tab.on("request", (req) => { if (req.method() === "POST" && new URL(req.url()).pathname === path) sent.push(path); });
  return sent;
};
const press = (tab: Page, id: string) => tab.evaluate((id) => page.invoke(id, "press"), id);
const dialog = (tab: Page) => tab.getByRole("dialog");

test("a person's press asks at once", async ({ page: tab }) => {
  const sent = sends(tab, "/api/security/scan");
  await settled(tab, "/security");
  await tab.locator('[data-el="security/scan"]').click();
  await expect.poll(() => sent.length).toBe(1);
  await expect(dialog(tab)).toHaveCount(0);
});

test("Zorec's press waits for a person, who sees what is asked", async ({ page: tab }) => {
  const sent = sends(tab, "/api/security/scan");
  await settled(tab, "/security");
  expect(await press(tab, "security/scan")).toMatchObject({ ok: true, waits: "confirmation" });
  await expect(dialog(tab)).toContainText("vulnerabilities");
  await tab.waitForTimeout(500);
  expect(sent).toEqual([]);
  expect(await press(tab, "asking/yes")).toMatchObject({ ok: false, reason: expect.stringMatching(/^Only you can /) });
  await dialog(tab).locator('[data-el="asking/yes"]').click();
  await expect.poll(() => sent.length).toBe(1);
  await expect(dialog(tab)).toHaveCount(0);
});

test("saying no sends nothing", async ({ page: tab }) => {
  const sent = sends(tab, "/api/security/scan");
  await settled(tab, "/security");
  await press(tab, "security/scan");
  await dialog(tab).locator('[data-el="asking/cancel"]').click();
  await expect(dialog(tab)).toHaveCount(0);
  expect(sent).toEqual([]);
});

test("a page that changes takes the question with it", async ({ page: tab }) => {
  const sent = sends(tab, "/api/security/scan");
  await settled(tab, "/security");
  await press(tab, "security/scan");
  await expect(dialog(tab)).toBeVisible();
  await tab.evaluate(() => { location.hash = "/jobs"; });
  await expect(dialog(tab)).toHaveCount(0);
  expect(sent).toEqual([]);
});

test("a second question is refused while one is open", async ({ page: tab }) => {
  await settled(tab, "/security");
  await press(tab, "security/scan");
  expect(await press(tab, "security/scan")).toMatchObject({ ok: false, reason: expect.stringContaining("open") });
});

test("Add reads the host's key only after a yes, and saying it is the right host stays a person's", async ({ page: tab }) => {
  const sent = sends(tab, "/api/onboarding/fingerprint");
  await settled(tab, "/infra/add");
  await press(tab, "systems/add/way/lan");
  await dialog(tab).locator('[data-el="asking/yes"]').click();
  const add = tab.locator('[data-el^="systems/add/search/hosts/"][data-el$="/add"]').first();
  await expect(add).toBeVisible({ timeout: 20_000 });
  const id = await add.getAttribute("data-el");
  expect(await press(tab, id!)).toMatchObject({ ok: true, waits: "confirmation" });
  expect(sent).toEqual([]);
  await dialog(tab).locator('[data-el="asking/yes"]').click();
  await expect.poll(() => sent.length).toBe(1);
  await expect(tab.locator('[data-el="systems/add/identity/yes"]')).toBeVisible();
  expect(await press(tab, "systems/add/identity/yes")).toMatchObject({ ok: false, reason: expect.stringMatching(/^Only you can /) });
});

test("a key somebody just typed goes out by their own press alone", async ({ page: tab }) => {
  const sent = sends(tab, "/api/vulnerability-data/test");
  // The demo runs the service itself; the form for one's own shows otherwise.
  await tab.route("**/api/vulnerability-data", async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, json: { ...(await res.json()), provider: "none" } });
  });
  await settled(tab, "/apps/system");
  await tab.locator('input[name="vulnerability-address"]').fill("https://advisories.example.org");
  await tab.locator('input[name="vulnerability-key"]').fill("made-up-key");
  expect(await press(tab, "vulnerability/external/test")).toMatchObject({ ok: false, reason: expect.stringMatching(/^Only you can /) });
  await expect(dialog(tab)).toHaveCount(0);
  expect(sent).toEqual([]);
});

/** The form for one's own vulnerability data service; the demo runs the service itself. */
async function ownService(tab: Page) {
  await tab.route("**/api/vulnerability-data", async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, json: { ...(await res.json()), provider: "none" } });
  });
  await settled(tab, "/apps/system");
  // The page can come to rest before this answer is drawn: the field is what the tests need.
  await expect(tab.locator('input[name="vulnerability-address"]')).toBeVisible({ timeout: 15_000 });
}
const fill = (tab: Page, id: string, value: string) => tab.evaluate(([i, v]) => page.invoke(i, "set", v), [id, value]);
const bodies = (tab: Page, path: string) => {
  const sent: unknown[] = [];
  tab.on("request", (req) => { if (req.method() === "POST" && new URL(req.url()).pathname === path) sent.push(req.postDataJSON().address); });
  return sent;
};

test("while a question is open Zorec changes nothing on the page, and the yes sends what was shown", async ({ page: tab }) => {
  const sent = bodies(tab, "/api/vulnerability-data/test");
  await ownService(tab);
  expect(await fill(tab, "vulnerability/external/address", "https://a.example.org")).toEqual({ ok: true });
  expect(await press(tab, "vulnerability/external/test")).toMatchObject({ ok: true, waits: "confirmation" });
  await expect(dialog(tab)).toContainText("https://a.example.org");
  expect(await fill(tab, "vulnerability/external/address", "https://b.example.org")).toMatchObject({ ok: false, reason: expect.stringContaining("Another question is open") });
  expect(sent).toEqual([]);
  await dialog(tab).locator('[data-el="asking/yes"]').click();
  await expect.poll(() => sent).toEqual(["https://a.example.org"]);
});

test("a yes to a sentence that no longer holds sends nothing", async ({ page: tab }) => {
  const sent = bodies(tab, "/api/vulnerability-data/test");
  await ownService(tab);
  await fill(tab, "vulnerability/external/address", "https://a.example.org");
  await press(tab, "vulnerability/external/test");
  await expect(dialog(tab)).toContainText("https://a.example.org");
  // Whatever changes the page under the open question: here the field, as if typed.
  await tab.locator('input[name="vulnerability-address"]').evaluate((input: HTMLInputElement) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "https://b.example.org");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await expect(tab.locator('input[name="vulnerability-address"]')).toHaveValue("https://b.example.org");
  await dialog(tab).locator('[data-el="asking/yes"]').click();
  await expect(dialog(tab)).toHaveCount(0);
  expect(sent).toEqual([]);
});

test.describe("in German", () => {
  test.use({ locale: "de-DE" });
  test("the whole question is in the reader's language", async ({ page: tab }) => {
    await settled(tab, "/security");
    await press(tab, "security/scan");
    const german = catalog("de");
    for (const text of ["It only asks or tests and changes nothing that lasts.", "Cancel", "Yes, do it", "OpsTend looks for vulnerabilities on your systems."])
      await expect(dialog(tab)).toContainText(german[text]);
  });
});
