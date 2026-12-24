// A page may repeat what was typed into it (a title, a label). With "share typed values" switched
// on such a repetition goes to Zorec, but never what was typed into a secret field: also when the
// field itself carries the sign, and is no password field the browser hides.
import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** What goes to Zorec when the page's heading repeats what was just typed into the field. */
async function told(page: Page, field: string, text: string) {
  await page.locator(field).fill(text);
  await page.locator("#main h1").first().evaluate((heading, said) => { heading.textContent = `Repeats ${said} here`; }, text);
  const asked = page.waitForRequest((r) => r.url().endsWith("/api/zorec") && r.method() === "POST");
  await page.locator("#zorec-q").fill("What is on this page?");
  await page.locator("#zorec-q").press("Enter");
  return (await asked).postDataJSON().page.title as string;
}

test.beforeEach(async ({ page }) => {
  await page.route("**/api/zorec/status", async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, json: { ...(await res.json()), share_typed: true } });
  });
  await page.route("**/api/zorec", (route) => route.fulfill({ json: { text: "Fine.", source: "rules", model: null, provider: null, seconds: null, links: [], actions: [], ui: [] } }));
  await settled(page, "/infra/add?where=external");
  await page.keyboard.press("Control+Shift+K");
});

const FIELD = '[data-el="systems/add/external/address"] input';

test("shared typed values include an ordinary field", async ({ page }) => {
  expect(await told(page, FIELD, "garden-shed")).toBe("Repeats garden-shed here");
});

for (const [sign, value] of [["data-zorec-private", ""], ["data-kind", "secret"], ["data-kind", "password"]] as const)
  test(`what was typed into a field that carries ${sign}${value && `=${value}`} itself is not told`, async ({ page }) => {
    await page.locator(FIELD).evaluate((input, [name, to]) => input.setAttribute(name, to), [sign, value] as const);
    expect(await told(page, FIELD, "made-up-word-4712")).toBe("Repeats … here");
  });
