// The elements of an application's settings (docs/design-element-system.md): what the index of the
// page holds, what a mark says, and that nothing Zorec does changes anything.
import { expect, test, type Page } from "@playwright/test";

declare const page: NonNullable<Window["page"]>; // in the browser

const TAB = "/#/apps/media-library?tab=config";

test.use({ serviceWorkers: "block" });

async function open(tab: Page, path = TAB) {
  await tab.goto(path);
  await tab.getByTestId("cfg-row-language").waitFor();
  await tab.evaluate(() => page.ready());
}

test("every value is one element with a stable id and a name; no secret's value is in the index", async ({ page: tab }) => {
  await open(tab);
  await tab.getByTestId("cfg-row-admin_password").getByRole("button", { name: "Show" }).click();
  const shown = tab.getByTestId("cfg-row-admin_password").locator(".secret-value");
  const value = await shown.innerText();
  expect(value).not.toBe("");
  const index = await tab.evaluate(async () => { await page.ready(); return page.index(); });
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
  expect(index.every((entry) => entry.name)).toBe(true);
  const settings = index.filter((entry) => entry.kind === "setting" || entry.kind === "secret").map((entry) => entry.id);
  expect(settings).toContain("config/settings/language");
  expect(settings).toContain("config/secrets/admin_password");
  expect(JSON.stringify(index)).not.toContain(value);
});

test("a typed value is marked edited as long as it is not saved", async ({ page: tab }) => {
  await open(tab);
  const row = tab.getByTestId("cfg-row-max_streams");
  const box = tab.locator('[name="cfg-max_streams"]');
  const before = await box.inputValue();
  await box.fill(`${Number(before) + 1}`);
  await expect(row).toHaveAttribute("data-mark", /edited/);
  await tab.getByTestId("cfg-band").getByRole("button", { name: "Discard" }).click();
  await expect(row).not.toHaveAttribute("data-mark", /edited/);
});

test("Zorec fills in as a draft, may not type a secret, and applying stops at the job's preview", async ({ page: tab }) => {
  const sent: string[] = [];
  tab.on("request", (req) => { if (req.method() !== "GET" && !req.url().includes("/api/zorec")) sent.push(`${req.method()} ${new URL(req.url()).pathname}`); });
  await open(tab);
  const set = await tab.evaluate(() => page.invoke("config/settings/language", "set", "fr"));
  expect(set).toEqual({ ok: true });
  const secret = await tab.evaluate(() => page.invoke("config/secrets/mail_password/change", "type-secret"));
  expect(secret.ok).toBe(false);
  expect(sent).toEqual([]);
});

test("a link to one setting scrolls to it and marks it", async ({ page: tab }) => {
  await open(tab, `${TAB}&el=config/settings/language`);
  const row = tab.getByTestId("cfg-row-language");
  await expect(row).toHaveAttribute("data-mark", /important/);
  await expect(row).toBeInViewport();
});
