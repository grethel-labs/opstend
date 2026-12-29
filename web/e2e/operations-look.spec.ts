import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// Operations, the first sheet and the tour in the look (docs/design-look.md, sections 7 and 9).

// The service worker would answer what the routes of a test should answer.
test.use({ serviceWorkers: "block" });

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const SIZES = [
  { width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 1180, height: 820 },
  { width: 390, height: 844 }, { width: 844, height: 390 },
];

const app = (n: number) => ({
  id: `svc-${n}`, name: `Service ${n}`, kind: "application", state: n === 2 ? "failed" : "running",
  url: n % 2 ? `https://s${n}.workshop.example` : null, local_url: `http://10.20.10.${n}:8080`,
  sign_in: n % 3 === 0, site: "Workshop", host_name: "nuc-a", host_down: n === 3,
});

for (const count of [0, 1, 20]) {
  test(`the card to open a service holds with ${count} services on a phone`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/web-apps", (route) => route.fulfill({ json: Array.from({ length: count }, (_, i) => app(i + 1)) }));
    await settled(page, "/");
    const card = page.locator('[data-el="ops/services-box"]');
    await expect(card.getByRole("heading", { name: "Open a service" })).toBeVisible();
    if (count === 0) await expect(card).toContainText("No service with a web interface yet.");
    else {
      await expect(card.getByRole("link", { name: "https://s1.workshop.example" })).toHaveAttribute("href", "https://s1.workshop.example");
      await expect(card.getByRole("link", { name: "https://s1.workshop.example" })).toHaveAttribute("target", "_blank");
      await expect(card.locator(".line")).toHaveCount(count);
    }
    const found = await sticksOut(page);
    expect(found.out).toEqual([]);
    expect(found.overflow).toBeLessThanOrEqual(0);
  });
}

test("waiting jobs are notes that only a person approves, one after the other", async ({ page }) => {
  // The entrance is over after a moment and leaves nothing to read: note each delay as it begins.
  await page.addInitScript(() => {
    const seen: number[] = [];
    Object.assign(window, { noteDelays: seen });
    new MutationObserver((changes) => {
      for (const { target } of changes) {
        const el = target as HTMLElement;
        if (el.dataset.enter === "note") seen.push(Math.round(parseFloat(getComputedStyle(el).animationDelay) * 1000));
      }
    }).observe(document, { subtree: true, attributes: true, attributeFilter: ["data-enter"] });
  });
  await settled(page, "/");
  const notes = page.locator('[data-el="ops/waits"] .ops-note');
  await expect(notes.first()).toBeVisible();
  const index = await page.evaluate(() => window.page!.index());
  const rows = index.filter((e) => /^ops\/waits\/[^/]+$/.test(e.id));
  expect(rows.length).toBe(await notes.count());
  const approve = index.find((e) => e.id === `${rows[0].id}/approve`)!;
  expect(approve.actions).toEqual([{ name: "press", effect: "change" }]);
  expect(await page.evaluate((id) => window.page!.invoke(id, "press"), approve.id)).toMatchObject({ ok: false });
  await expect.poll(() => page.evaluate(() => (window as unknown as { noteDelays: number[] }).noteDelays))
    .toEqual(Array.from({ length: rows.length }, (_, i) => i * 50));
});

test("on a phone what waits for a person comes before the warnings and the first steps", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await settled(page, "/");
  const top = async (of: ReturnType<Page["locator"]>) => (await of.boundingBox())!.y;
  const note = page.locator('[data-el="ops/waits"] .ops-note').first();
  await expect(note).toBeVisible();
  expect(await top(note)).toBeLessThan(844);
  expect(await top(note)).toBeLessThan(await top(page.locator('[data-el="ops/first-steps"]')));
});

test("with reduced motion the notes are simply there", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await settled(page, "/");
  const note = page.locator('[data-el="ops/waits"] .ops-note').first();
  await expect(note).toBeVisible();
  expect(await note.evaluate((el) => el.getAnimations().length)).toBe(0);
});

test("the sheet answers five questions and is in the navigation", async ({ page }) => {
  await settled(page, "/sheet");
  for (const question of ["What is all this?", "What do I have to do?", "What happens by itself?", "Is something wrong right now?", "Where do I find what?"]) {
    await expect(page.getByRole("heading", { name: question })).toBeVisible();
  }
  await expect(page.getByRole("link", { name: "Your fleet on one sheet" })).toBeVisible();
  const index = await page.evaluate(() => window.page!.index());
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(index.some((e) => e.id === "sheet/tour")).toBe(true);
});

// The setup link of the installer opens `#/setup?code=…`, and the person is still on that
// address when the account is made.
for (const start of ["/", "/#/setup?code=AAAA-BBBB-CCCC"]) test(`a person who signs in at ${start} with steps to do lands on the sheet`, async ({ page }) => {
  let signedIn = false;
  await page.route("**/api/session", async (route) => {
    if (route.request().method() === "POST") {
      signedIn = true;
      return route.fulfill({ json: { ok: true } });
    }
    if (signedIn) return route.continue();
    return route.fulfill({ json: { user: null, setup: false, joining: false, needs_code: false, node: { name: "n", address: "10.0.0.1" }, demo: false, version: "1.0.0" } });
  });
  await page.goto(start);
  await page.getByLabel("User name").fill("demo");
  await page.getByLabel("Password").fill("the demo asks for none");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Your fleet on one sheet", level: 1 })).toBeVisible();
});

async function tourFits(page: Page) {
  const card = await page.locator(".tour-card").boundingBox();
  const marked = page.locator('[data-mark="important"]');
  await expect(marked).toHaveCount(1);
  await expect.poll(async () => {
    const box = await marked.boundingBox();
    // What is marked is in sight: in the page it starts above the card; in the navigation
    // (the bar of a phone) it stands clear below it.
    return box !== null && card !== null && box.y >= -6 && (box.y < card.y - 24 || box.y >= card.y + card.height);
  }).toBe(true);
}

for (const size of SIZES) {
  test(`every step of the tour stands clear at ${size.width} by ${size.height}`, async ({ page }) => {
    await page.setViewportSize(size);
    await settled(page, "/sheet");
    await page.locator('[data-el="sheet/tour"]').click();
    const card = page.locator(".tour-card");
    await expect(card).toBeVisible();
    for (let step = 1; step <= 6; step++) {
      await expect(card).toContainText(`Tour · ${step} of 6`);
      await tourFits(page);
      // The page ends where the card starts.
      await expect.poll(async () => {
        const main = await page.locator(".shell .main").boundingBox();
        const box = await card.boundingBox();
        return main!.y + main!.height - box!.y;
      }).toBeLessThanOrEqual(0);
      expect((await sticksOut(page)).out).toEqual([]);
      if (step < 6) await page.locator('[data-el="tour/next"]').click();
    }
    await page.locator('[data-el="tour/end"]').click();
    await expect(card).toHaveCount(0);
    await expect(page.locator('[data-mark="important"]')).toHaveCount(0);
  });
}

test("the tour goes with the keyboard alone, Escape ends it, going elsewhere ends it", async ({ page }) => {
  await settled(page, "/sheet");
  await page.locator('[data-el="sheet/tour"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-el="tour/next"]')).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator(".tour-card")).toContainText("Tour · 2 of 6");
  await page.keyboard.press("Escape");
  await expect(page.locator(".tour-card")).toHaveCount(0);
  await page.locator('[data-el="nav/operations"]').click();
  await expect(page.getByRole("heading", { name: "Operations" })).toBeVisible();
  await settled(page, "/sheet");
  await page.locator('[data-el="sheet/tour"]').click();
  await expect(page.locator(".tour-card")).toContainText("Tour · 1 of 6");
  await page.locator('[data-el="nav/security"]').click();
  await expect(page.locator(".tour-card")).toHaveCount(0);
});

// A sign-in service brings the person back with a new page load: the page does not stay
// open between "nobody is signed in" and "somebody is".
test("a person who comes back from the sign-in service lands on the sheet, a reload does not", async ({ page }) => {
  let signedIn = false;
  await page.route("**/api/session", async (route) => {
    if (signedIn) return route.continue();
    return route.fulfill({ json: { user: null, setup: false, joining: false, needs_code: false, node: { name: "n", address: "10.0.0.1" }, demo: false, version: "1.0.0" } });
  });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  signedIn = true;
  await page.reload();
  await expect(page.getByRole("heading", { name: "Your fleet on one sheet", level: 1 })).toBeVisible();
  await page.goto("/#/");
  await expect(page.getByRole("heading", { name: "Operations", level: 1 })).toBeVisible();
  await page.reload();
  await settled(page, "/");
  await expect(page.getByRole("heading", { name: "Operations", level: 1 })).toBeVisible();
});

type Json = Record<string, any>;

/** Answers the overview with what the demo says, changed by the test. */
async function overview(page: Page, change: (data: Json) => void) {
  await page.route("**/api/overview", async (route) => {
    const data = await (await route.fetch()).json();
    change(data);
    await route.fulfill({ json: data });
  });
}

const incident = (n: number, state: string) => ({ id: `i${n}`, target: `host/h${n}`, title: `Thing ${n}`, detail: "x", severity: "high", state, job_id: null });

test("the state word of every row stands at its right edge", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await overview(page, (data) => {
    data.incidents = [incident(1, "needs_operator")];
    data.unhealthy = [];
    data.working = [{ ...data.decisions[0], id: "w1", title: "Go", reason: "x", state: "running", not_before: null }];
    data.insights = [{ id: "n1", severity: "low", title: "A", detail: "b", fix: null }];
    // A short and a long title: beside the long one there is no room for the time. What the
    // demo's log holds depends on what ran on it before, so the test brings its own.
    data.activity = ["Go", "Check the copy of an application outside the fleet, from the storage it was put into, and say what it holds"]
      .map((title, seq) => ({ seq, at: "2026-01-01T12:00:00Z", actor: "demo", action: "job.start", target: "workload/x", job_id: null, outcome: "ok", detail: { title } }));
  });
  await settled(page, "/");
  for (const list of ["ops/incidents", "ops/working", "ops/insights", "ops/sites", "ops/activity/entries"]) {
    const gaps = await page.locator(`[data-el="${list}"] .line`).evaluateAll((lines) => lines.map((line) => {
      const word = line.querySelector(".row.between > :last-child")!.getBoundingClientRect();
      return Math.round(line.getBoundingClientRect().right - word.right);
    }));
    expect(gaps.length, list).toBeGreaterThan(0);
    for (const gap of gaps) expect(Math.abs(gap - 18), `${list}: ${gaps}`).toBeLessThanOrEqual(3);
  }
  const gaps = await page.locator('[data-el="ops/control"] .fact').evaluateAll((facts) => facts.map((fact) => {
    const dd = fact.querySelector("dd")!;
    const range = document.createRange();
    range.selectNodeContents(dd);
    return Math.round(fact.getBoundingClientRect().right - range.getBoundingClientRect().right);
  }));
  for (const gap of gaps) expect(Math.abs(gap), `control: ${gaps}`).toBeLessThanOrEqual(3);
});

test("the sheet names what needs a person first, by its state, and says how much more there is", async ({ page }) => {
  await overview(page, (data) => {
    data.incidents = [incident(1, "handling"), incident(2, "waiting"), incident(3, "handling"), incident(4, "needs_operator"), incident(5, "handling")];
    data.unhealthy = [];
  });
  await settled(page, "/sheet");
  const part = page.locator(".sheet-part", { has: page.getByRole("heading", { name: "Is something wrong right now?" }) });
  const boxes = part.locator(".drawn-box");
  await expect(boxes).toHaveCount(4);
  await expect(boxes.nth(0)).toContainText("Thing 4");
  await expect(boxes.nth(0)).toContainText("Needs you");
  await expect(boxes.nth(1)).toContainText("Thing 2");
  await expect(boxes.nth(1)).toContainText("Waiting");
  await expect(boxes.nth(2)).toContainText("Being fixed");
  await expect(part).toContainText("1 more thing is not in order.");
});

test("what OpsTend does by itself and what it asks stand side by side, without an arrow", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await settled(page, "/sheet");
  const self = page.locator('[data-el="sheet/self"]');
  await expect(self.locator(".drawn-box")).toHaveCount(2);
  await expect(self.locator(".flow-way")).toHaveCount(0);
  // Both at one moment: another file on the same demo pauses the automation, and the notice about it
  // moves both boxes down between two measurements.
  const [a, b] = await self.locator(".drawn-box").evaluateAll((all) => all.map((one) => one.getBoundingClientRect().y));
  expect(Math.abs(a - b)).toBeLessThanOrEqual(2);
});

test("in the first steps only the title is underlined", async ({ page }) => {
  await settled(page, "/sheet");
  const step = page.locator('[data-el="sheet/steps"] .line .text-link').first();
  const line = (at: ReturnType<Page["locator"]>) => at.evaluate((el) => getComputedStyle(el).textDecorationLine);
  expect(await line(step)).toBe("none");
  expect(await line(step.locator(".title"))).toBe("underline");
});

test("on a phone a warning's button stands under its words, on one line", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/disaster", async (route) => route.fulfill({ json: { ...(await (await route.fetch()).json()), kit: null, stale: false } }));
  await settled(page, "/");
  for (const id of ["ops/own-backup", "ops/first-steps"]) {
    const button = page.locator(`[data-el="${id}"]`);
    const box = (await button.boundingBox())!;
    const words = (await button.locator("xpath=preceding-sibling::span").boundingBox())!;
    expect(box.height, id).toBeLessThanOrEqual(48);
    expect(box.y, id).toBeGreaterThanOrEqual(words.y + words.height);
  }
});

test("the fix of a network finding names its call, as on the Network page", () => {
  for (const file of ["../src/pages/Operations.tsx", "../src/pages/network/overview.tsx"]) {
    const source = readFileSync(new URL(file, import.meta.url), "utf8");
    expect(source, file).toContain('call="POST /api/network/insights/{}/fix"');
  }
});

test("on a phone what is wrong stands one below the other, and its link is only as wide as its words", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await settled(page, "/sheet");
  const part = page.locator(".sheet-part", { has: page.getByRole("heading", { name: "Is something wrong right now?" }) });
  const [a, b] = await Promise.all([0, 1].map(async (n) => (await part.locator(".drawn-box").nth(n).boundingBox())!));
  expect(b.y).toBeGreaterThanOrEqual(a.y + a.height);
  await page.setViewportSize({ width: 1440, height: 900 });
  expect((await page.locator('[data-el="sheet/wrong/open"]').boundingBox())!.width).toBeLessThan(400);
});
