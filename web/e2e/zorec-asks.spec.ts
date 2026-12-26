// A call that only asks or tests: a person's press sends it at once, Zorec's opens a
// confirmation and sends nothing until a person says yes (issue #776).
import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";

declare const page: NonNullable<Window["page"]>; // in the browser

test.use({ serviceWorkers: "block" });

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
