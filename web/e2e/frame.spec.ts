import { expect, test, type Page } from "@playwright/test";
import { hold, loaded } from "./components/parts";
import { settled, sticksOut, violations } from "./pages";

// What stands around every page: the navigation by room, the search above, the sheet "More".
// The rule itself (width, height → how many) is tested in nav.unit.spec.ts.
const ROUTES: Record<string, string> = {
  Operations: "/", Systems: "/infra", Applications: "/apps", "Jobs and log": "/jobs", Network: "/network", Security: "/security", Updates: "/updates",
  Subscriptions: "/subscriptions", "Cluster and roles": "/cluster", Settings: "/settings", "My API keys": "/keys", "Your fleet on one sheet": "/sheet", "My subscriptions": "/subscriptions/mine",
};
const SIZES = [
  { name: "a PC", width: 1440, height: 900, bar: "Main navigation", shown: 13 },
  { name: "a tablet upright", width: 820, height: 1180, bar: "Quick navigation", shown: 10 },
  { name: "a phone across", width: 844, height: 390, bar: "Quick navigation", shown: 4 },
  { name: "a phone", width: 390, height: 844, bar: "Quick navigation", shown: 4 },
];
// The answers changed here have to reach the page past its cache.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));
const nav = (page: Page, name: string) => page.getByRole("navigation", { name });
const areaLinks = (page: Page) => page.locator('[data-el^="nav/"][data-kind="link"]');
const search = (page: Page) => page.getByRole("searchbox", { name: "Search", exact: true });

for (const { name, width, height, bar, shown } of SIZES)
  test(`on ${name} every area is one or two presses away`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await settled(page, "/");
    await expect(page.locator(".nav, .tabbar")).toHaveCount(1);
    await expect(nav(page, bar)).toBeVisible();
    await expect(nav(page, bar).locator('[data-el^="nav/"][data-kind="link"]')).toHaveCount(shown);
    for (const path of Object.values(ROUTES)) {
      const inBar = nav(page, bar).locator(`[data-el^="nav/"][href="#${path}"]`);
      if (await inBar.count()) await inBar.click();
      else {
        await nav(page, bar).getByRole("button", { name: "More" }).click();
        await page.getByRole("dialog", { name: "All other areas" }).locator(`a[href="#${path}"]`).click();
        await expect(page.getByRole("dialog")).toHaveCount(0);
      }
      await expect(page).toHaveURL(new RegExp(`#${path}$`));
    }
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
  });

test("the entry of the open page is the current one, also on a page below it", async ({ page }) => {
  await settled(page, "/hosts/linux:edge-01");
  await expect(page.locator('nav [aria-current="page"]')).toHaveText(["Systems"]);
  await page.goto("/#/subscriptions/mine");
  await expect(page.locator('nav [aria-current="page"]')).toHaveText(["My subscriptions"]);
  // In the narrow rail it is under More, and More says so.
  await page.setViewportSize({ width: 820, height: 1180 });
  await expect(page.locator('nav [aria-current="page"]')).toHaveCount(0);
  await expect(page.locator('.nav [data-holds-current]')).toContainText("More");
});

test("the window grows and no area changes its place in the row", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await settled(page, "/");
  const inOrder = ["/", "/infra", "/apps", "/jobs", "/network", "/security", "/updates", "/subscriptions", "/cluster", "/settings"].map((path) => `#${path}`);
  for (const [width, height, count] of [[320, 700, 3], [390, 700, 4], [560, 700, 6], [699, 700, 8], [700, 640, 7], [820, 1180, 10]]) {
    await page.setViewportSize({ width, height });
    await expect(areaLinks(page)).toHaveCount(count);
    expect(await areaLinks(page).evaluateAll((all) => all.map((a) => a.getAttribute("href")))).toEqual(inOrder.slice(0, count));
  }
});

test("decisions that wait are counted at Operations, in words for a reader", async ({ page }) => {
  await page.route("**/api/overview", async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    await route.fulfill({ json: { ...overview, decisions: [overview.decisions[0], overview.decisions[0]] } });
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await settled(page, "/jobs");
    await expect(page.locator('[data-el="nav/operations"] .count')).toHaveText("2");
    await expect(page.locator('[data-el="nav/operations"]')).toHaveAccessibleName(/(Operations|Ops).*2 decisions wait/);
  }
});

test.describe("the line above", () => {
  test("holds the search and nothing else to press", async ({ page }) => {
    for (const [width, height] of [[1440, 900], [820, 1180], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await settled(page, "/");
      await expect(search(page)).toBeVisible();
      await expect(page.locator(".top button")).toHaveCount(0);
    }
  });

  test("Ctrl+K goes there, the arrows go through what was found, Escape clears it", async ({ page }) => {
    await settled(page, "/");
    await page.keyboard.press("Control+k");
    await expect(search(page)).toBeFocused();
    await page.keyboard.type("nuc");
    const hits = page.locator(".search-results a");
    await expect(hits.first()).toContainText("nuc-a");
    await page.keyboard.press("ArrowDown");
    await expect(hits.first()).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(search(page)).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Escape");
    await expect(search(page)).toBeFocused();
    await expect(search(page)).toHaveValue("");
    await expect(page.locator(".search-results")).toHaveCount(0);
    await page.keyboard.type("nuc-a");
    await expect(hits.first()).toContainText("nuc-a");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/hosts\//);
    await expect(search(page)).toHaveValue("");
  });

  test("Enter opens Zorec's window with what was typed, and nothing is sent yet", async ({ page }) => {
    const asked: string[] = [];
    page.on("request", (request) => { if (request.method() === "POST" && request.url().includes("/api/zorec")) asked.push(request.url()); });
    await settled(page, "/");
    await search(page).fill("why is the backup late");
    await search(page).press("Enter");
    await expect(page.getByRole("complementary", { name: "Zorec" })).toBeVisible();
    await expect(page.locator("#zorec-q")).toHaveValue("why is the backup late");
    await expect(page.locator("#zorec-q")).toBeFocused();
    await expect(search(page)).toHaveValue("");
    expect(asked).toEqual([]);
  });

  test("what is found and the way to Zorec can also be pressed", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await settled(page, "/");
    await search(page).fill("nuc-a");
    await page.locator(".search-results a").first().click();
    await expect(page).toHaveURL(/#\/hosts\//);
    await search(page).fill("zzz nothing of that name");
    await page.locator(".search-results").getByRole("button", { name: "Ask Zorec" }).click();
    await expect(page.locator("#zorec-q")).toHaveValue("zzz nothing of that name");
  });
});

test("the colours can be changed at every size", async ({ page }) => {
  for (const [width, height] of [[1440, 900], [820, 1180], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await settled(page, "/");
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    if (width < 1100) await page.getByRole("button", { name: "More" }).click();
    await page.getByRole("button", { name: "Change theme" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  }
});

test.describe("movement", () => {
  test("a new page comes in from below; a tab of the same page does not", async ({ page }) => {
    await settled(page, "/jobs");
    await loaded(page);
    const main = page.locator("main#main");
    await expect(main).not.toHaveAttribute("data-enter");
    await hold(page);
    await page.evaluate(() => { location.hash = "#/settings"; });
    await expect(main).toHaveAttribute("data-enter", "page");
    expect(await main.evaluate((node) => getComputedStyle(node).animationName)).toBe("look-up");
    await page.clock.runFor(700);
    await expect(main).not.toHaveAttribute("data-enter");
    await page.evaluate(() => { location.hash = "#/settings?tab=users"; });
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(main).not.toHaveAttribute("data-enter");
  });

  test("More comes in as a sheet from below and gives the focus back when it is closed", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await settled(page, "/");
    await loaded(page);
    const more = page.getByRole("button", { name: "More" });
    await more.focus();
    await hold(page);
    await page.keyboard.press("Enter");
    const sheet = page.getByRole("dialog", { name: "All other areas" });
    await expect(sheet).toBeVisible();
    await expect(sheet).toHaveAttribute("data-enter", "sheet");
    await page.clock.runFor(700);
    // The movement itself is the browser's: when it is over, the sheet stands on the lower edge.
    await expect.poll(() => sheet.evaluate((node) => { const box = node.getBoundingClientRect(); return [Math.round(box.width), Math.round(box.bottom)]; })).toEqual([390, 844]);
    await page.keyboard.press("Escape");
    await page.clock.runFor(200);
    await expect(sheet).toHaveCount(0);
    await expect(more).toBeFocused();
  });

  test("More has a name and no accessibility violations", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 390, height: 844 });
    await settled(page, "/");
    await page.getByRole("button", { name: "More" }).click();
    await expect(page.getByRole("dialog", { name: "All other areas" }).getByRole("link", { name: "Settings" })).toBeVisible();
    expect(await violations(page)).toEqual([]);
  });

  test("with less movement asked for nothing moves", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await settled(page, "/jobs");
    await page.evaluate(() => { location.hash = "#/settings"; });
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    await expect(page.locator("main#main")).not.toHaveAttribute("data-enter");
    expect(await page.evaluate(() => document.querySelector(".shell")!.getAnimations({ subtree: true }).length)).toBe(0);
  });
});

test("the end of a page stays free for Zorec's figure", async ({ page }) => {
  for (const [width, height] of [[1440, 900], [820, 1180], [844, 390], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await settled(page, "/infra");
    // Room is measured in the layout: Chromium scrolls to whole pixels only, so where the end
    // of the page lands on the screen can be a fraction of a pixel off.
    const { room, below } = await page.evaluate(() => {
      scrollTo(0, document.documentElement.scrollHeight);
      const main = document.querySelector("main#main")!;
      const end = main.getBoundingClientRect().bottom;
      const bar = document.querySelector(".tabbar")?.getBoundingClientRect().height ?? 0;
      return { room: end - main.lastElementChild!.getBoundingClientRect().bottom - bar, below: end - innerHeight };
    });
    expect(room, `${width} × ${height}`).toBeGreaterThanOrEqual(96);
    expect(below, `${width} × ${height}: the end of the page is reached`).toBeLessThan(1);
    expect(await page.evaluate(() => getComputedStyle(document.querySelector("main#main")!).getPropertyValue("--zorec-room"))).toMatch(/^\d+px$/);
  }
});

test("a person who only has keys sees their three pages at once, also on a phone", async ({ page }) => {
  await page.route("**/api/session", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...(await response.json()), role: "ai" } });
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/#/account");
    await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
    await expect(areaLinks(page)).toHaveCount(3);
    await expect(page.getByRole("button", { name: "More" })).toHaveCount(0);
    await expect(page.locator('nav [aria-current="page"]')).toHaveText(["Account"]);
    expect(await violations(page)).toEqual([]);
  }
});

for (const locale of ["en", "de", "fr", "it", "es"])
  test.describe(`in ${locale}`, () => {
    test.use({ locale });
    test("every short name fits under its sign", async ({ page }) => {
      for (const [width, height, count] of [[820, 1180, 10], [320, 700, 3], [499, 700, 5], [500, 700, 5], [699, 700, 8]]) {
        await page.setViewportSize({ width, height });
        await settled(page, "/keys");
        await expect(areaLinks(page)).toHaveCount(count);
        await page.evaluate(() => document.fonts.ready);
        const tight = await page.locator(".nav-areas .navi, .tabbar .navi").evaluateAll((all) => all.flatMap((entry) => {
          const words = document.createRange();
          words.selectNodeContents(entry.querySelector(".navi-name")!);
          const [name, box] = [words.getBoundingClientRect(), entry.getBoundingClientRect()];
          return name.left < box.left || name.right > box.right ? [`${entry.textContent}: ${Math.round(name.width)} in ${Math.round(box.width)} px`] : [];
        }));
        expect(tight, `${width} px`).toEqual([]);
      }
    });
  });
