import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

// The online demo is built from recordings. A page that asks for something that was not
// recorded would be broken for every visitor, so every page is opened and any such
// request fails the test.

const misses = (page: Page) => page.evaluate(() => (window as unknown as { demoMisses: string[] }).demoMisses);

// A page that never gets its data stays "loading". Slow CI machines need more than the
// usual five seconds; the message then says which page and what it was missing.
async function settled(page: Page) {
  await expect(page.locator("main#main")).toBeVisible();
  const loading = page.locator("main#main").getByText("Loading …");
  await loading.first().waitFor({ state: "detached", timeout: 15_000 }).catch(() => undefined);
  expect(await loading.count(), `${page.url()} still loads; not recorded: ${JSON.stringify(await misses(page))}`).toBe(0);
}

const PAGES = [
  "/", "/infra", "/infra?tab=guests", "/apps", "/apps?filter=available", "/apps?filter=sandboxes", "/apps/system", "/apps/sources", "/apps/program/whoami", "/apps/new",
  "/apps/mqtt-broker",
  "/network", "/network/topology", "/network/devices", "/network/clients", "/network/networks", "/network/path", "/network/vpn",
  "/security", "/updates", "/jobs", "/cluster", "/settings", "/settings?tab=notifications", "/settings?tab=users",
  "/settings?tab=signin", "/settings?tab=ai", "/settings?tab=api", "/settings?tab=connections", "/settings?tab=general",
  "/settings?tab=entry", "/apps/kuma",
];

test("every page of the online demo has its data and keeps to its Content-Security-Policy", async ({ page }) => {
  test.setTimeout(120_000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => m.text().startsWith("CSP:") && errors.push(m.text()));
  await page.addInitScript(() => document.addEventListener("securitypolicyviolation", (e) =>
    console.error(`CSP: ${e.violatedDirective} ${e.blockedURI}`)));
  await page.goto("./#/");
  await expect(page.locator('meta[http-equiv="Content-Security-Policy"]')).toHaveAttribute("content", /connect-src 'self' https:\/\/huggingface\.co/);
  await expect(page.locator('[data-zorec="online-demo"]')).toContainText("Online demo");
  for (const path of PAGES) {
    await page.goto(`./#${path}`);
    await settled(page);
    await page.waitForTimeout(path.includes("topology") ? 2500 : 150);
    expect(await misses(page), path).toEqual([]);
  }
  expect(errors).toEqual([]);
});

test("every row of the main lists opens its details", async ({ page }) => {
  test.setTimeout(120_000);
  for (const list of ["/infra", "/infra?tab=guests", "/apps", "/jobs", "/network/devices"]) {
    await page.goto(`./#${list}`);
    await settled(page);
    // a host is a box, a guest a row with its link; the lists not moved yet still have clickable rows
    const rows = page.locator("main#main :is(tbody tr.link, tbody tr td:first-child .text-link, .host-row .hostbox-head .text-link)");
    const count = Math.min(await rows.count(), 12);
    // these three open something from every row, so finding none would mean nothing was tried
    if (["/infra", "/infra?tab=guests", "/network/devices"].includes(list)) expect(count, `${list} has rows`).toBeGreaterThan(0);
    for (let i = 0; i < count; i++) {
      await page.goto(`./#${list}`);
      await rows.nth(i).click();
      await settled(page);
      await page.waitForTimeout(120);
      expect(await misses(page), `${list} row ${i}`).toEqual([]);
    }
  }
});

test("a job can be previewed, approved and watched, and the rest says it cannot", async ({ page }) => {
  await page.goto("./#/infra?tab=guests");
  await page.getByRole("cell", { name: /^photos/ }).click();
  await page.getByRole("button", { name: "Snapshot" }).click();
  await page.getByRole("button", { name: "Create preview" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 10_000 });
  await page.goto("./#/settings?tab=api");
  await page.locator('input[name="token-name"]').fill("test");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.locator("main#main")).toContainText("The online demo cannot do this");
});

test("the online demo speaks English too", async ({ page }) => {
  await page.goto("./#/settings?tab=general");
  await page.locator('select[name="language"]').selectOption("en");
  await expect(page.locator('[data-zorec="online-demo"]')).toContainText("Online demo with example data.");
  await page.goto("./#/apps");
  await expect(page.getByRole("heading", { name: "Applications" })).toBeVisible();
  expect(await misses(page)).toEqual([]);
});

// Every other language, with the expected texts from its catalog.
const LANGUAGES: { code: string }[] = JSON.parse(readFileSync(new URL("../src/languages.json", import.meta.url), "utf8"));
const catalog = (code: string): Record<string, string> =>
  JSON.parse(readFileSync(new URL(`../../src/opstend/locales/${code}.json`, import.meta.url), "utf8"));
for (const code of LANGUAGES.map((l) => l.code).filter((c) => c !== "en")) {
  const text = catalog(code)["Online demo with example data."];
  const heading = catalog(code)["Applications"];
  test(`the online demo speaks ${code}`, async ({ page }) => {
    await page.goto("./#/settings?tab=general");
    await page.locator('select[name="language"]').selectOption(code);
    await expect(page.locator('[data-zorec="online-demo"]')).toContainText(text);
    await page.goto("./#/apps");
    await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    expect(await misses(page)).toEqual([]);
  });
}
