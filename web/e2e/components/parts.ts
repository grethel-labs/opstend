import { expect, test, type Page } from "@playwright/test";
import { violations } from "../pages";

// What every base component is held to, on the demo page #/demo/parts. The spec of each
// component calls `everyPart` with its section and then tests what is its own.
declare const page: NonNullable<Window["page"]>; // in the browser

export async function open(tab: Page) {
  await tab.goto("/#/demo/parts");
  await tab.locator("main.ed-parts").waitFor();
  await loaded(tab);
}

/** The page has all its elements. `ready` gives up after 3 seconds, a busy machine can need more to start. */
export const loaded = (tab: Page) => expect(() => tab.evaluate(() => page.ready())).toPass();

export const at = (tab: Page, id: string) => tab.locator(`[data-el="${id}"]`);
/** What the index says about it once the page stands still. */
export const find = (tab: Page, id: string) => tab.evaluate(async (i) => { await page.ready(); return page.find(i); }, id);
export const invoke = (tab: Page, id: string, action: string, input?: unknown) =>
  tab.evaluate(([i, a, v]) => page.invoke(i as string, a as string, v), [id, action, input]);
export const note = (tab: Page) => at(tab, "note");

/** The drawn outline stands inside this element. */
export const drawn = (tab: Page, id: string) => at(tab, id).locator("svg.pen path").first();

/** `ids`: the elements of the component; `targets`: those a finger has to hit. */
export function everyPart(section: string, ids: string[], targets: string[]) {
  test("each is in the index with a name, once, below its section", async ({ page: tab }) => {
    await open(tab);
    const branch = await tab.evaluate((s) => page.index({ under: s }), section);
    for (const id of ids) {
      const entry = branch.find((e) => e.id === id);
      expect(entry, id).toBeTruthy();
      expect(entry!.name, id).not.toBe("");
    }
    expect(await tab.evaluate(() => page.twice())).toEqual([]);
  });

  for (const scheme of ["light", "dark"] as const)
    test(`no accessibility violations, also with every kind of mark (${scheme})`, async ({ page: tab }) => {
      await tab.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await open(tab);
      expect(await violations(tab)).toEqual([]);
      await tab.evaluate((all) => {
        const kinds = ["important", "edited", "missing", "problem", "new", "done"] as const;
        all.forEach((id, i) => page.mark(id, kinds[i % 6], "Look at this."));
      }, ids);
      await expect(tab.locator(".mark-under, [data-mark]").first()).toBeAttached();
      expect(await violations(tab)).toEqual([]);
    });

  if (targets.length)
    for (const width of [390, 1440])
      test(`targets are at least 44 px at ${width} px, text at least 12 px, nothing sticks out`, async ({ page: tab }) => {
        await tab.setViewportSize({ width, height: 844 });
        await open(tab);
        for (const id of targets) {
          const box = (await at(tab, id).boundingBox())!;
          expect(Math.min(box.width, box.height), id).toBeGreaterThanOrEqual(43.5);
        }
        const seen = await at(tab, section).evaluate((node) => ({
          small: [...node.querySelectorAll("*")].filter((e) => [...e.childNodes].some((n) => n.nodeType === 3 && n.nodeValue!.trim()) && parseFloat(getComputedStyle(e).fontSize) < 12).map((e) => e.textContent),
          over: document.documentElement.scrollWidth - innerWidth,
        }));
        expect(seen).toEqual({ small: [], over: 0 });
      });

  test("in forced colours the borders of the system stand and nothing is drawn", async ({ page: tab, browserName }) => {
    test.skip(browserName === "webkit", "WebKit has no forced colours");
    await tab.emulateMedia({ forcedColors: "active" });
    await open(tab);
    await expect(tab.locator(".pen")).toHaveCount(0);
    for (const id of targets) {
      const border = await at(tab, id).evaluate((node) => {
        const box = node.matches("[data-sketch]") ? node : node.querySelector("[data-sketch]");
        const style = box && getComputedStyle(box);
        return style && { widths: [style.borderTopWidth, style.borderBottomWidth], colour: style.borderBottomColor, ground: getComputedStyle(document.body).backgroundColor };
      });
      if (!border) continue; // no outline of its own: a quiet button, a tab that is not chosen
      expect(border.widths.some((w) => parseFloat(w) >= 1), id).toBe(true);
      expect(border.colour, id).not.toBe(border.ground);
    }
  });

  test("with less movement asked for nothing moves", async ({ page: tab }) => {
    await tab.emulateMedia({ reducedMotion: "reduce" });
    await open(tab);
    const moving = await at(tab, section).evaluate((node) => ({
      animations: node.getAnimations({ subtree: true }).length,
      transitions: [...node.querySelectorAll("*")].filter((e) => parseFloat(getComputedStyle(e).transitionDuration) > 0).length,
    }));
    expect(moving).toEqual({ animations: 0, transitions: 0 });
  });
}

/** Time in the page stands still from here on; `tab.clock.runFor` lets it go on. So a test sees
 * a movement for certain, however slow the machine is. */
export async function hold(tab: Page) {
  await tab.clock.install();
  await tab.clock.pauseAt(Date.now() + 60_000);
}

/** Press an element without waiting for frames, which do not come while time stands still. */
export const press = (tab: Page, id: string) => tab.evaluate((el) => document.querySelector<HTMLElement>(`[data-el="${el}"]`)!.click(), id);
