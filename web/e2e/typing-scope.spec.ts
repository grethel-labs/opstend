import { expect, test, type Page } from "@playwright/test";
import { hold } from "./components/parts";
import { settled } from "./pages";

// What is not typed yet is painted transparent by a highlight rule (look/typed.css). The rule
// names the element being typed: without one the browser works it out on every element.
test.use({ serviceWorkers: "block" });

const TEXT = "**Sensors** is down since *14:02*.\n\n- The disk of `pi-sensor` is **full**\n- The last backup is from today\n\nFree some room first, then start it again; the readings of the last hour are kept on the sensors and arrive by themselves.";

/** The selectors of the loaded stylesheets that have a highlight, each on its own. */
const highlights = (page: Page) => page.evaluate(() => {
  const found: string[] = [];
  const walk = (rules: CSSRuleList) => {
    for (const rule of rules) {
      if (rule instanceof CSSStyleRule) found.push(...rule.selectorText.split(/,(?![^(]*\))/).filter((one) => one.includes("::highlight(")).map((one) => one.trim()));
      if ("cssRules" in rule) walk(rule.cssRules as CSSRuleList);
    }
  };
  for (const sheet of document.styleSheets) walk(sheet.cssRules);
  return found;
});

test("no highlight rule holds for every element", async ({ page }) => {
  await settled(page, "/jobs");
  const found = await highlights(page);
  expect(found.length).toBeGreaterThan(0);
  const everywhere = found.filter((one) => one.split("::highlight(")[0].replace(/:root|\bhtml\b|\bbody\b|[\s*>+~]/g, "") === "");
  expect(everywhere).toEqual([]);
});

test("nothing that is not typed yet is seen, also in bold words, lists and code, and all of it after", async ({ page }) => {
  await page.route("**/api/zorec", (route) => route.fulfill({ json: { text: TEXT, source: "rules", model: null, provider: null, seconds: null, links: [], actions: [], ui: [] } }));
  await settled(page, "/jobs");
  await page.getByRole("button", { name: /^Ask Zorec/ }).click();
  await expect(page.locator("#zorec-q")).toBeFocused();
  await expect(page.getByRole("complementary", { name: "Zorec" })).not.toHaveAttribute("data-enter");
  await hold(page);
  await page.locator("#zorec-q").fill("Why is Sensors down?");
  await page.locator("#zorec-q").press("Enter");
  const said = page.locator(".zorec .msg:not(.me) .says");
  await expect(said).toHaveAttribute("data-typing");

  const last = said.getByText("Free some room first");
  const shot = async (what = said) => (await page.screenshot({ clip: (await what.boundingBox())!, caret: "hide" })).toString("base64");
  /** How the place looks with nothing in it. Only asked for once every other picture is taken:
   * right after an element is shown again WebKit paints it without its highlight for a moment,
   * and a picture taken then shows letters that are hidden. */
  const empty = async (what = said) => {
    await what.evaluate((node: HTMLElement) => { node.style.visibility = "hidden"; });
    const picture = await shot(what);
    await what.evaluate((node: HTMLElement) => { node.style.visibility = ""; });
    return picture;
  };
  const start = await shot();
  await page.clock.runFor(200);
  await expect(said).toHaveAttribute("data-typing");
  const begun = await shot();
  const waiting = await shot(last);

  await page.clock.runFor(650);
  await expect(said).not.toHaveAttribute("data-typing");
  const after = await shot();
  await page.evaluate(() => CSS.highlights.clear());
  expect(after, "nothing is left hidden").toBe(await shot());
  const whole = await shot(last);

  const blank = await empty();
  const blankLast = await empty(last);
  expect(start, "at the start").toBe(blank);
  expect(begun, "typing has begun").not.toBe(blank);
  expect(waiting, "the last paragraph waits").toBe(blankLast);
  expect(whole).not.toBe(blankLast);
  expect(await said.locator("[data-untyped]").count()).toBe(0);
});
