// Nothing moves away from under a finger while a page is still loading (#943): every page of
// the app (e2e/pages.ts, so a new one is here by itself) is opened with all its answers held,
// which are then let in one at a time, the last one asked for first. No button, field or tab
// that was drawn may move. See src/elements/turns.tsx. Other orders, too slow for every
// run: TURNS_ORDER=first (as asked), TURNS_ORDER=each (every answer once after all others).
import { expect, test, type APIResponse, type Page, type Route } from "@playwright/test";
import { PAGES } from "./pages";

// What the service worker fetches cannot be held by a test; with motion, a place is not final.
test.use({ serviceWorkers: "block", contextOptions: { reducedMotion: "reduce" } });
// An answer may still be on its way through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** The reads of a page, held until the test lets each one in. The session and the stream of
 * events pass: without them there is no page. */
async function held(page: Page) {
  const waiting: Route[] = [];
  // Asked again (the demo's clock runs on), a read gets what it got before: this is about
  // loading, not about what a change of the data does to a page.
  const given = new Map<string, APIResponse>();
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() !== "GET" || path === "/api/session" || path === "/api/stream") return route.continue();
    const known = given.get(route.request().url());
    if (known) return route.fulfill({ response: known });
    waiting.push(route);
  });
  const answer = async (route: Route) => {
    const response = await route.fetch();
    given.set(route.request().url(), response);
    await route.fulfill({ response });
  };
  const forget = () => {
    waiting.length = 0;
    given.clear();
  };
  return { waiting, answer, forget };
}

const drawn = () => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));

/** Where everything stands that a person can press or type into, by what it is. */
function places(page: Page) {
  return page.evaluate(() => {
    const out: Record<string, [number, number]> = {};
    const seen = new Map<string, number>();
    for (const el of document.querySelectorAll<HTMLElement>("main :is(button, input, select, textarea, summary, a[data-el], [role=tab], [role=switch])")) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height || !el.checkVisibility({ checkVisibilityCSS: true })) continue;
      const at = el.dataset.el ?? el.closest<HTMLElement>("[data-el]")?.dataset.el ?? el.tagName;
      const what = `${at} «${(el.textContent || el.getAttribute("aria-label") || "").trim().slice(0, 30)}»`;
      seen.set(what, (seen.get(what) ?? 0) + 1);
      out[`${what}#${seen.get(what)}`] = [Math.round(box.left + window.scrollX), Math.round(box.top + window.scrollY)];
    }
    return out;
  });
}

const ORDER = process.env.TURNS_ORDER ?? "last";

/** Open a page and let its answers in one at a time, the one `next` names; what moved, and
 * what was asked for. */
async function load(page: Page, path: string, { waiting, answer }: Awaited<ReturnType<typeof held>>, next: (all: Route[]) => number) {
  await page.goto(`/#${path}`);
  await expect.poll(() => waiting.length).toBeGreaterThan(0);
  const before = new Map<string, [number, number]>();
  const moved = new Map<string, string>();
  const asked = new Set<string>();
  const look = async (after: string) => {
    for (const [what, [x, y]] of Object.entries(await places(page))) {
      const first = before.get(what);
      if (!first) before.set(what, [x, y]);
      else if (Math.hypot(x - first[0], y - first[1]) > 1 && !moved.has(what)) moved.set(what, `${what}: ${first} → ${x},${y} after ${after}`);
    }
  };
  // Asked for one after the other: a moment without a new question ends the page.
  const more = () => expect.poll(() => waiting.length, { timeout: 400, intervals: [50] }).toBeGreaterThan(0).then(() => true, () => false);
  while (waiting.length || (await more())) {
    const [route] = waiting.splice(next(waiting), 1);
    await answer(route);
    await page.evaluate(drawn);
    await page.waitForTimeout(30);
    const url = new URL(route.request().url()).pathname;
    asked.add(url);
    await look(url);
  }
  // Nothing is left waiting for a thing that never comes.
  await expect(page.locator("[data-later]")).toHaveCount(0, { timeout: 2000 });
  return { moved: [...moved.values()], asked };
}

for (const [width, height] of [[1440, 900], [412, 915]]) {
  test.describe(`at ${width} px, while the answers come in`, () => {
    test.use({ viewport: { width, height } });
    for (const path of PAGES) {
      test(`nothing moves on ${path}`, async ({ page }) => {
        const reads = await held(page);
        const { moved, asked } = await load(page, path, reads, ORDER === "first" ? () => 0 : (all) => all.length - 1);
        expect(moved).toEqual([]);
        if (ORDER !== "each") return;
        test.setTimeout(45_000 * asked.size);
        for (const kept of asked) {
          await page.goto("about:blank");
          reads.forget();
          // Every other answer first; `kept` only once nothing else is asked for.
          const again = await load(page, path, reads, (all) => Math.max(0, all.findIndex((r) => new URL(r.request().url()).pathname !== kept)));
          expect(again.moved, `with ${kept} last`).toEqual([]);
        }
      });
    }
  });
}

test("what is not drawn yet is nobody's to press, and after ten seconds nothing is held back", async ({ page }) => {
  await page.clock.install();
  const waiting: Route[] = [];
  await page.route("**/api/hosts", (route) => { waiting.push(route); });
  await page.goto("/#/");
  // Under the fleet, which waits for its machines.
  const count = page.locator('[data-el="ops/count/hosts"]');
  await expect(page.locator('[data-el="ops/fleet"]').getByTestId("loading")).toBeVisible();
  await expect(count).toBeHidden();
  const known = () => page.evaluate(() => window.page!.index().some((e) => e.id === "ops/count/hosts"));
  expect(await known()).toBe(false);
  await page.clock.fastForward(10_000);
  await expect(count).toBeVisible();
  expect(await known()).toBe(true);
  expect(waiting.length).toBeGreaterThan(0);
});

for (const provider of ["none", "managed"]) {
  test(`"Publish a port" keeps its place when the answer takes longer than ten seconds (${provider})`, async ({ page }) => {
    await page.setViewportSize({ width: 412, height: 915 });
    await page.clock.install();
    const waiting: Route[] = [];
    await page.route("**/api/public-entry", (route) => { waiting.push(route); });
    await page.goto("/#/guests/pve:home:101");
    await expect.poll(() => waiting.length).toBeGreaterThan(0);
    await page.clock.fastForward(10_000);
    await expect(page.locator('[data-el="console/open"]')).toBeVisible();
    await expect(page.locator("[data-later]")).toHaveCount(0);
    const before = await places(page);
    const answer = await waiting[0].fetch();
    for (const route of waiting) await route.fulfill({ response: answer, json: { ...(await answer.json()), provider } });
    const button = page.getByTestId("publish-port");
    if (provider === "none") await expect(button).toHaveAttribute("title", /Settings, Public access/);
    else await expect(button).toBeEnabled();
    await page.evaluate(drawn);
    expect(await places(page)).toEqual(before);
  });
}

test("what was drawn stays when something above it starts to wait", async ({ page }) => {
  await page.goto("/#/");
  const count = page.locator('[data-el="ops/count/hosts"]');
  await expect(count).toBeVisible();
  await page.evaluate(() => {
    const later = document.createElement("span");
    later.setAttribute("data-waits-load", "");
    document.querySelector("main")!.prepend(later);
    const after = document.createElement("p");
    after.id = "added";
    after.textContent = "added";
    document.querySelector("main")!.append(after);
  });
  await expect(page.locator("#added")).toBeHidden();
  await expect(count).toBeVisible();
});

test("a browser without checkVisibility (Safari before 17.4) gets the page, and holds back the same", async ({ page }) => {
  await page.addInitScript(() => { delete (Element.prototype as { checkVisibility?: unknown }).checkVisibility; });
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  let release: () => void = () => undefined;
  const held = new Promise<void>((done) => { release = done; });
  await page.route("**/api/hosts", async (route) => { await held; await route.continue(); });
  await page.goto("/#/");
  const count = page.locator('[data-el="ops/count/hosts"]');
  await expect(page.locator('[data-el="ops/fleet"]').getByTestId("loading")).toBeVisible();
  await expect(count).toBeHidden();
  release();
  await expect(count).toBeVisible();
  expect(errors).toEqual([]);
});

test("the place where the end of a firewall change is read out is there before its news", async ({ page }) => {
  await page.route("**/api/proxmox/firewall-*", () => undefined);
  await page.goto("/#/infra/clusters");
  await expect(page.locator("main").getByTestId("loading").first()).toBeVisible();
  const said = page.locator("main [data-announces]");
  await expect(said).toHaveCount(1);
  expect(await said.evaluate((el) => !el.closest("[data-later]"))).toBe(true);
});
