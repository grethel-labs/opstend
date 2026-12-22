import { expect, test, type Page } from "@playwright/test";

declare const page: NonNullable<Window["page"]>; // in the browser

async function open(tab: Page, motion: "reduce" | "no-preference" = "no-preference") {
  await tab.emulateMedia({ reducedMotion: motion });
  await tab.goto("/#/demo/drawings");
  await tab.locator(".typed").waitFor();
  await tab.evaluate(() => page.ready());
}

/** Press a button of the demo and look at the sentence in every frame until it is complete. */
const watch = (tab: Page, button: string) => tab.evaluate(async (name) => {
  const typed = document.querySelector<HTMLElement>(".typed")!;
  const [whole, seen] = [typed.children[0], typed.children[1]];
  const box = () => { const { width, height } = typed.parentElement!.getBoundingClientRect(); return `${width} ${height}`; };
  // Where every line ends; an end of the typed part exactly there gives one more, empty piece.
  const ends = () => {
    const lines = new Map<number, number>();
    for (const { top, right, width } of seen.getClientRects()) if (width > 0) lines.set(Math.round(top), Math.max(Math.round(right), lines.get(Math.round(top)) ?? 0));
    return JSON.stringify([...lines]);
  };
  const before = whole.textContent;
  document.querySelector<HTMLElement>(`[data-el="typed/${name}"]`)!.click();
  while (whole.textContent === before) await new Promise(requestAnimationFrame);
  const start = performance.now();
  const text = whole.textContent!;
  const [boxes, lines, shown] = [new Set<string>(), new Set<string>(), [] as number[]];
  for (;;) {
    boxes.add(box());
    lines.add(ends());
    shown.push(seen.children[0].textContent!.length);
    if (seen.textContent !== text) return { broken: seen.textContent };
    if (!seen.children[1].textContent) break;
    await new Promise(requestAnimationFrame);
  }
  return { text, ms: performance.now() - start, boxes: boxes.size, lines: lines.size, first: shown[0], frames: shown.length, forward: shown.every((n, i) => i === 0 || n >= shown[i - 1]) };
}, button);

for (const [width, height] of [[1440, 900], [390, 844]])
  test(`a sentence of any length is typed within 0.8 s; its box and its lines stay, a reader has it at once (${width} px)`, async ({ page: tab }) => {
    await tab.setViewportSize({ width, height });
    await open(tab);
    for (const button of ["long", "short"]) {
      const seen = await watch(tab, button);
      expect(seen).toMatchObject({ boxes: 1, lines: 1, forward: true });
      expect(seen.first).toBeLessThan(seen.text!.length / 2);
      expect(seen.frames).toBeGreaterThan(3);
      expect(seen.ms).toBeGreaterThan(300);
      expect(seen.ms, "0.8 s and what a busy machine adds").toBeLessThan(1000);
    }
    await expect(tab.locator(".typed > [aria-live=polite]")).toHaveText("Good evening. Two things wait for you.");
    await expect(tab.locator(".typed > [aria-hidden=true]")).toHaveText("Good evening. Two things wait for you.");
  });

for (const [what, skip] of [["a click", (tab: Page) => tab.mouse.click(5, 5)], ["a key", (tab: Page) => tab.keyboard.press("Shift")]] as const)
  test(`${what} shows the rest at once`, async ({ page: tab }) => {
    await open(tab);
    // Time stands still, so only the click or the key can finish it.
    await tab.clock.install();
    await tab.clock.pauseAt(Date.now() + 60_000);
    await tab.evaluate(() => document.querySelector<HTMLElement>('[data-el="typed/long"]')!.click());
    const later = tab.locator(".typed-later");
    await expect(later).not.toBeEmpty();
    await skip(tab);
    await expect(later).toBeEmpty();
  });

test("what is added to a sentence goes on where the typing was", async ({ page: tab }) => {
  await open(tab);
  await expect(tab.locator(".typed-later")).toBeEmpty();
  const seen = await watch(tab, "more");
  expect(seen.first).toBeGreaterThanOrEqual("Good evening. Two things wait for you.".length);
  expect(seen.ms).toBeLessThan(500);
});

test("with less movement it is there at once", async ({ page: tab }) => {
  await open(tab, "reduce");
  expect(await watch(tab, "long")).toMatchObject({ frames: 1 });
});
