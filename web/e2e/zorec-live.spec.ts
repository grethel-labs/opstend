import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// While a question runs: what Zorec is doing, and how to stop it.
test.use({ serviceWorkers: "block" });

const zorec = (page: Page) => page.getByRole("complementary", { name: "Zorec" });
const box = (page: Page) => page.locator("#zorec-q");
const notes = (page: Page) => zorec(page).locator(".zorec-notes li");

/** Lines that arrive one by one while the test looks, which a routed answer cannot do. */
async function byLine(page: Page) {
  await page.addInitScript(() => {
    const real = window.fetch;
    const w = window as unknown as { say?: (line: object) => void; stopped?: boolean };
    window.fetch = async (input, init) => {
      if (input !== "/api/zorec" || init?.method !== "POST") return real(input, init);
      const lines = new ReadableStream<Uint8Array>({
        start(c) {
          w.say = (line) => c.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`));
          init.signal?.addEventListener("abort", () => { w.stopped = true; c.error(new DOMException("stopped", "AbortError")); });
        },
      });
      return new Response(lines, { headers: { "content-type": "application/x-ndjson" } });
    };
  });
}
const say = (page: Page, line: object) => page.evaluate((l) => (window as unknown as { say: (line: object) => void }).say(l), line);
const step = (n: number, state: string, text: string) => ({ type: "step", n, state, text });

async function ask(page: Page, question: string) {
  await page.getByRole("button", { name: /^Ask Zorec/ }).click();
  await expect(box(page)).toBeFocused();
  await box(page).fill(question);
  await box(page).press("Enter");
}

for (const [width, height] of [[1440, 900], [320, 640]])
  test(`at ${width} px the steps stand where the answer will be, then make room for it`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await byLine(page);
    await settled(page, "/jobs");
    await ask(page, "What is wrong?");
    await expect(notes(page)).toHaveText(["thinking …"]);
    await expect(page.getByRole("button", { name: "What is going on?" })).toHaveCount(0); // the room is for the steps
    await say(page, step(1, "running", "Looking up: Jobs"));
    await say(page, { type: "keepalive" });
    await say(page, step(1, "done", "Looking up: Jobs"));
    await say(page, step(2, "running", "Asking the model with a very long line that has to wrap on a phone"));
    await expect(notes(page)).toHaveText([/✓ Looking up: Jobs/, /→ Asking the model/]);
    expect((await sticksOut(page)).out).toEqual([]);
    await say(page, { type: "answer", text: "All is well.", source: "rules", model: null, provider: null, seconds: null, links: [], actions: [], ui: [] });
    await expect(zorec(page).getByText("All is well.")).toBeVisible();
    await expect(notes(page)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  });

test("Stop ends the question, by keyboard, and gives it back", async ({ page }) => {
  await byLine(page);
  await settled(page, "/jobs");
  await ask(page, "What is wrong?");
  const stop = page.getByRole("button", { name: "Stop" });
  await expect(page.getByRole("button", { name: "Send" })).toHaveCount(0);
  await box(page).fill("");
  await box(page).press("Tab");
  await expect(stop).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(zorec(page).getByText("Stopped. Nothing was changed.")).toBeVisible();
  await expect(page.getByRole("button", { name: "What is going on?" })).toBeVisible();
  await expect(box(page)).toHaveValue("What is wrong?");
  await expect(box(page)).toBeFocused();
  expect(await page.evaluate(() => (window as unknown as { stopped?: boolean }).stopped)).toBe(true);
});

test("a refusal that comes among the lines is said as ever", async ({ page }) => {
  await byLine(page);
  await settled(page, "/jobs");
  await ask(page, "What is wrong?");
  await say(page, { type: "error", status: 429, detail: "Too many questions. Wait a moment." });
  await expect(zorec(page).getByText("Too many questions. Wait a moment.")).toBeVisible();
});
