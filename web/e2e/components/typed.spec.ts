import { expect, test, type Page } from "@playwright/test";
import { hold, loaded, press } from "./parts";

async function open(tab: Page, motion: "reduce" | "no-preference" = "no-preference") {
  await tab.emulateMedia({ reducedMotion: motion });
  await tab.goto("/#/demo/drawings");
  await tab.locator(".typed").waitFor();
  await loaded(tab);
  await expect(tab.locator(".typed-later")).toBeEmpty();
  await hold(tab);
}

/** What is there of the sentence now. */
const look = (tab: Page) => tab.locator(".typed").evaluate((typed) => {
  const [whole, seen] = [typed.children[0], typed.children[1]];
  const { width, height } = typed.parentElement!.getBoundingClientRect();
  // Where every line ends; an end of the typed part exactly there gives one more, empty piece.
  const lines = new Map<number, number>();
  for (const { top, right, width: wide } of seen.getClientRects()) if (wide > 0) lines.set(Math.round(top), Math.max(Math.round(right), lines.get(Math.round(top)) ?? 0));
  return { text: whole.textContent!, both: seen.textContent!, shown: seen.children[0].textContent!.length, box: `${width} ${height}`, lines: JSON.stringify([...lines]) };
});

const FRAME = 16;

/** Press a button of the demo and look at the sentence in every frame until it is complete.
 * The time is the page's own, so a busy machine changes nothing. */
async function watch(tab: Page, button: string) {
  const before = (await look(tab)).text;
  await press(tab, `typed/${button}`);
  await expect.poll(async () => (await look(tab)).text).not.toBe(before);
  const seen = [await look(tab)];
  while (seen.at(-1)!.shown < seen[0].text.length && seen.length < 100) {
    await tab.clock.runFor(FRAME);
    seen.push(await look(tab));
  }
  const { text } = seen[0];
  const shown = seen.map((s) => s.shown);
  return {
    text, first: shown[0], frames: shown.length, ms: (shown.length - 1) * FRAME, whole: seen.every((s) => s.text === text && s.both === text),
    boxes: new Set(seen.map((s) => s.box)).size, lines: new Set(seen.map((s) => s.lines)).size, forward: shown.every((n, i) => i === 0 || n >= shown[i - 1]),
  };
}

for (const [width, height] of [[1440, 900], [390, 844]])
  test(`a sentence of any length is typed within 0.8 s; its box and its lines stay, a reader has it at once (${width} px)`, async ({ page: tab }) => {
    await tab.setViewportSize({ width, height });
    await open(tab);
    for (const button of ["long", "short"]) {
      const seen = await watch(tab, button);
      expect(seen).toMatchObject({ whole: true, boxes: 1, lines: 1, forward: true });
      expect(seen.first).toBeLessThan(seen.text.length / 2);
      expect(seen.frames).toBeGreaterThan(3);
      expect(seen.ms).toBeGreaterThan(300);
      expect(seen.ms, "0.8 s and the frame it ends in").toBeLessThanOrEqual(800 + 2 * FRAME);
    }
    await expect(tab.locator(".typed > [aria-live=polite]")).toHaveText("Good evening. Two things wait for you.");
    await expect(tab.locator(".typed > [aria-hidden=true]")).toHaveText("Good evening. Two things wait for you.");
  });

for (const [what, skip] of [["a click", (tab: Page) => tab.mouse.click(5, 5)], ["a key", (tab: Page) => tab.keyboard.press("Shift")]] as const)
  test(`${what} shows the rest at once`, async ({ page: tab }) => {
    await open(tab);
    // Time stands still, so only the click or the key can finish it.
    await press(tab, "typed/long");
    const later = tab.locator(".typed-later");
    await expect(later).not.toBeEmpty();
    await skip(tab);
    await expect(later).toBeEmpty();
  });

test("what is added to a sentence goes on where the typing was", async ({ page: tab }) => {
  await open(tab);
  const seen = await watch(tab, "more");
  expect(seen.whole).toBe(true);
  expect(seen.first).toBeGreaterThanOrEqual("Good evening. Two things wait for you.".length);
  expect(seen.ms).toBeLessThan(500);
});

test("with less movement it is there at once", async ({ page: tab }) => {
  await open(tab, "reduce");
  expect(await watch(tab, "long")).toMatchObject({ frames: 1, whole: true });
});
