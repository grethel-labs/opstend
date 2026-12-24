import { expect, test, type Page } from "@playwright/test";
import { sticksOut } from "./pages";

// An outline out of sight is not drawn again at once. What it was drawn as before must not stay
// either: stretched to another size its strokes reach beyond the page (#798).
declare const page: NonNullable<Window["page"]>; // in the browser

/** Outlines that are shown with a drawing made for another size than their box has now. */
const stretched = (tab: Page) => tab.evaluate(() => [...document.querySelectorAll<SVGSVGElement>("svg.pen")].flatMap((svg) => {
  const [, , width, height] = svg.getAttribute("viewBox")!.split(" ").map(Number);
  const box = (svg.parentElement as HTMLElement);
  const [w, h] = [box.offsetWidth, box.offsetHeight];
  return w && h && (Math.abs(w - width) > 1 || Math.abs(h - height) > 1) ? [`${box.parentElement!.dataset.el}: drawn ${width} × ${height}, is ${w} × ${h}`] : [];
}));

/** Open a page on a wide screen and wait until its data is there: more outlines than the frame has. */
async function open(tab: Page, route: string) {
  await tab.setViewportSize({ width: 1440, height: 900 });
  await tab.goto(`/#${route}`);
  await expect.poll(() => tab.locator("main .sketch").count()).toBeGreaterThan(5);
  await tab.evaluate(() => page.ready());
}

for (const route of ["/apps/sources", "/security"])
  test(`outlines out of sight keep no drawing of another size (${route})`, async ({ page: tab }) => {
    await open(tab, route);
    // From the wide page to a phone, and nothing is scrolled.
    await tab.setViewportSize({ width: 390, height: 844 });
    await tab.evaluate(() => page.ready());
    await expect.poll(() => stretched(tab)).toEqual([]);
    expect((await sticksOut(tab)).out).toEqual([]);
  });

test("an outline that lost its drawing is drawn anew when it comes into sight", async ({ page: tab }) => {
  await open(tab, "/apps/sources");
  await tab.setViewportSize({ width: 390, height: 844 });
  await tab.evaluate(() => page.ready());
  // The last button of the page: far below the screen.
  const last = tab.locator('[data-el="sources/add-docker-hub"] > .sketch');
  await last.evaluate((e) => e.scrollIntoView({ block: "center" }));
  await expect(last.locator("svg.pen")).toHaveCount(1);
  await expect.poll(() => stretched(tab)).toEqual([]);
});
