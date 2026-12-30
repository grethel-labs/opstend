import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { contrast } from "./look-rules";
import { settled } from "./pages";

// A control that is switched off and says why can be reached, does nothing whatever presses
// it, and shows its reason beside it. Before anybody is signed in: a form, and nothing sent.
test.use({ serviceWorkers: "block", contextOptions: { reducedMotion: "reduce" } });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const WHY = "Still missing: User name, Password";
const tip = (page: Page) => page.locator(".why-off");

/** The page to sign in: its button sends a form, and both fields are empty. */
async function door(page: Page) {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET") sent.push(r.url()); });
  await page.route("**/api/session", (route) => route.fulfill(route.request().method() === "GET"
    ? { json: { user: null, setup: false, joining: false, demo: false, version: "1.0.0" } } : { status: 401, json: { detail: "Wrong." } }));
  await page.goto("/");
  const button = page.getByRole("button", { name: "Sign in" });
  await expect(button).toBeDisabled();
  await page.evaluate(() => {
    const seen = window as unknown as { submits: number };
    seen.submits = 0;
    addEventListener("submit", () => { seen.submits++; }, true);
  });
  const nothing = async () => {
    expect(sent).toEqual([]);
    expect(await page.evaluate(() => (window as unknown as { submits: number }).submits)).toBe(0);
  };
  return { button, nothing };
}

const presses: Record<string, (button: Locator, page: Page) => Promise<unknown>> = {
  "a click": (button) => button.click({ force: true }),
  "a double click": (button) => button.dblclick({ force: true }),
  "Enter on the button": (button) => button.press("Enter"),
  "the space bar": (button) => button.press(" "),
  "Enter in a field of its form": (_button, page) => page.getByLabel("User name").press("Enter"),
  "a click of a script": (button) => button.evaluate((node: HTMLElement) => node.click()),
};
for (const [how, press] of Object.entries(presses)) {
  test(`${how} sends no form and shows the reason`, async ({ page }) => {
    const { button, nothing } = await door(page);
    const before = await page.evaluate(() => [document.documentElement.scrollHeight, document.querySelector("form")!.getBoundingClientRect().top]);
    await press(button, page);
    await expect(tip(page)).toHaveText(WHY);
    await expect(tip(page)).toHaveAttribute("role", "status");
    expect(await page.evaluate(() => [document.documentElement.scrollHeight, document.querySelector("form")!.getBoundingClientRect().top])).toEqual(before);
    await nothing();
  });
}

test("the reason goes with Escape, a press beside it, after a while, and once it no longer holds", async ({ page }) => {
  await page.clock.install();
  const { button } = await door(page);
  const show = async () => {
    await button.click({ force: true });
    await page.clock.runFor(50);
    await expect(tip(page)).toHaveText(WHY);
  };
  await show();
  await page.keyboard.press("Escape");
  await expect(tip(page)).toHaveCount(0);
  await show();
  await page.getByRole("heading").first().click();
  await expect(tip(page)).toHaveCount(0);
  await show();
  await page.clock.runFor(8000);
  await expect(tip(page)).toHaveCount(0);
  await show();
  await page.getByLabel("User name").evaluate((node: HTMLElement) => node.focus());
  await page.keyboard.type("anna");
  await expect(tip(page)).toHaveCount(0);
});

test("a box to tick that is off stays as it is, and says why", async ({ page }) => {
  await settled(page, "/apps/add?tab=compare");
  const box = page.locator('[data-el="compare/public"]');
  const input = box.locator("input");
  await expect(input).toBeDisabled();
  const ways = [
    () => input.click({ force: true }),
    () => box.locator(".tick-words").click({ force: true }),
    () => input.press(" "),
    () => input.evaluate((node: HTMLElement) => node.click()),
  ];
  for (const press of ways) {
    await press();
    await expect(tip(page)).toHaveText("Choose a category first.");
    await expect(input).not.toBeChecked();
    await page.keyboard.press("Escape");
    await expect(tip(page)).toHaveCount(0);
  }
  await page.locator('[data-el="compare/category"] select').selectOption({ index: 1 });
  await input.check();
  await expect(input).toBeChecked();
});

test("in a dialog the reason can be read, and Escape takes only the reason away", async ({ page }) => {
  await settled(page, "/guests/pve:home:101");
  await page.locator('[data-el="guest/snapshot"]').click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox").fill("");
  await dialog.locator("footer button[aria-disabled=true]").click({ force: true });
  await expect(dialog.locator(".why-off")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(tip(page)).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("at 320 px the reason is whole, over the bar and Zorec's button", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await settled(page, "/settings?tab=secrets");
  const button = page.getByRole("button", { name: "Create access" });
  // At every height of the screen, also behind the bar at the bottom.
  for (const block of ["start", "center", "end"] as const) {
    await button.evaluate((node, at) => node.scrollIntoView({ block: at }), block);
    await page.waitForTimeout(100);
    await button.evaluate((node: HTMLElement) => node.click());
    await expect(tip(page)).toHaveText("Give it a name.");
    const seen = await tip(page).evaluate((node) => {
      const box = node.getBoundingClientRect();
      // It lets a finger through, so for this question it does not.
      (node as HTMLElement).style.pointerEvents = "auto";
      const top = [[box.left + 3, box.top + 3], [box.right - 3, box.bottom - 3], [box.right - 3, box.top + 3], [box.left + 3, box.bottom - 3]].every(([x, y]) => document.elementFromPoint(x, y) === node);
      return { top, inside: box.left >= 0 && box.top >= 0 && box.right <= innerWidth && box.bottom <= innerHeight, cut: node.scrollWidth > node.clientWidth };
    });
    expect(seen).toEqual({ top: true, inside: true, cut: false });
  }
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`the reason is readable and has a name for a screen reader (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    const { button } = await door(page);
    await button.click({ force: true });
    await expect(tip(page)).toHaveText(WHY);
    await expect(button).toHaveAccessibleDescription(WHY);
    expect((await new AxeBuilder({ page }).include(".why-off").analyze()).violations).toEqual([]);
    expect(await contrast(page)).toEqual([]);
  });
}
