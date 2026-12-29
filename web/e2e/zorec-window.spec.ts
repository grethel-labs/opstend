import { expect, test, type Page } from "@playwright/test";
import { hold } from "./components/parts";
import { settled, sticksOut, violations } from "./pages";
import { smallTargets, zorecCovers } from "./look-rules";

// Zorec at the lower right: his figure on every size, his window, and how he says an answer.
test.use({ serviceWorkers: "block" });

const SIZES = [[1440, 900], [1180, 820], [820, 1180], [844, 390], [390, 844]];
const figure = (page: Page) => page.getByRole("button", { name: /^Ask Zorec/ });
const zorec = (page: Page) => page.getByRole("complementary", { name: "Zorec" });
/** Open him and wait until the window has come in, so that nothing measured moves with it. */
async function talk(page: Page) {
  await figure(page).click();
  await expect(box(page)).toBeFocused();
  await expect(zorec(page)).not.toHaveAttribute("data-enter");
}
const box = (page: Page) => page.locator("#zorec-q");
const TEXT = "**Sensors** is down since 14:02.\n\n- The disk of `pi-sensor` is full\n- The last backup is from today\n\nFree some room first, then start it again; the readings of the last hour are kept on the sensors and arrive by themselves.";
const answer = (text = TEXT) => ({ text, source: "rules", model: null, provider: null, seconds: null, links: [], actions: [], ui: [] });
const answers = (page: Page, text?: string) => page.route("**/api/zorec", (route) => route.fulfill({ json: answer(text) }));

for (const [width, height] of SIZES)
  test(`at ${width} × ${height} his figure covers no bar, and his window opens, fits and closes by keyboard`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await settled(page, "/jobs");
    await expect(figure(page)).toBeVisible();
    expect(await zorecCovers(page)).toEqual([]);
    const at = (await figure(page).boundingBox())!;
    expect(at.x + at.width).toBeGreaterThan(width - 40);
    const room = await page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--zorec-room")));
    expect(room).toBeGreaterThanOrEqual(width - at.x);

    await figure(page).focus();
    await page.keyboard.press("Enter");
    await expect(zorec(page)).toBeVisible();
    await expect(box(page)).toBeFocused();
    await expect(zorec(page)).not.toHaveAttribute("data-enter");
    await expect(page.locator(".zorec-fab")).toHaveCount(0); // never two of him
    const sides = await zorec(page).evaluate((node) => { const b = node.getBoundingClientRect(); return [b.left, b.top, innerWidth - b.right, innerHeight - b.bottom]; });
    expect(Math.min(...sides), `room at the four sides: ${sides}`).toBeGreaterThan(-0.5);
    expect((await smallTargets(page)).filter(({ what }) => !what.startsWith("0"))).toEqual([]);
    expect((await sticksOut(page)).out).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(zorec(page)).toHaveCount(0);
    await expect(figure(page)).toBeFocused();
    await page.keyboard.press("Control+Shift+K");
    await expect(zorec(page)).toBeVisible();
    await page.keyboard.press("Control+Shift+K");
    await expect(zorec(page)).toHaveCount(0);
  });

test("from 700 px the window stands at the right, below that it comes from the lower edge", async ({ page }) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await settled(page, "/jobs");
  await hold(page);
  await page.evaluate(() => document.querySelector<HTMLElement>(".zorec-fab")!.click());
  await expect(zorec(page)).toHaveAttribute("data-enter", "window");
  await page.clock.runFor(700);
  await expect(zorec(page)).not.toHaveAttribute("data-enter");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(async () => { const b = (await zorec(page).boundingBox())!; return [b.x, b.width, Math.round(b.y + b.height), b.y > 40]; }).toEqual([0, 390, 844, true]);
});

test("open longer than it took to come in, the window still goes out as a window", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await settled(page, "/jobs");
  await hold(page);
  await page.evaluate(() => document.querySelector<HTMLElement>(".zorec-fab")!.click());
  await expect(zorec(page)).toHaveAttribute("data-enter", "window");
  await page.clock.runFor(700);
  await expect(zorec(page)).not.toHaveAttribute("data-enter");
  await page.keyboard.press("Escape");
  await expect(zorec(page)).toHaveAttribute("data-leave", "window");
});

test("each command's result goes back to him on its own, under its first line", async ({ page }) => {
  const commands = ["uptime", "journalctl -n 40"].map((command) => ({ target: "host:linux:nuc-a", command, why: "to look", kind: "read_only", decision: "run" }));
  const sent: { results?: string[] }[] = [];
  await page.route("**/api/zorec/status", (route) => route.fulfill({ json: { mode: "model", capabilities: ["execute"], execution: { console: "confirm", chat: "auto", rounds: 1 } } }));
  await page.route("**/api/zorec", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: sent.length === 1 ? { ...answer("I will look."), commands } : answer("All fine.") });
  });
  await page.route("**/api/zorec/run", (route) => route.fulfill({ json: { code: 0, stdout: "x".repeat(3000), stderr: "" } }));
  await settled(page, "/jobs");
  await talk(page);
  await box(page).fill("How is nuc-a?");
  await box(page).press("Enter");
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1].results).toHaveLength(2);
  for (const [i, result] of sent[1].results!.entries()) {
    const [head, body] = result.split("\n");
    expect(head).toMatch(/^\$ .*exit 0\)$/);
    expect(head).toContain(commands[i].command);
    expect(body).toBe("x".repeat(3000));
  }
});

test.describe("an answer", () => {
  test("is typed: whole for a reader from the first moment, nothing moves, done within 0.8 seconds", async ({ page }) => {
    await answers(page);
    await settled(page, "/jobs");
    await talk(page);
    await hold(page);
    await box(page).fill("Why is Sensors down?");
    await box(page).press("Enter");
    const said = page.locator(".zorec .msg:not(.me) .says");
    await expect(said).toHaveAttribute("data-typing");
    // Everything is in the document already, and only once.
    await expect(said).toContainText("arrive by themselves.");
    await expect(page.getByText("The last backup is from today")).toHaveCount(1);
    await expect(page.locator(".zorec .log")).toHaveAttribute("aria-live", "polite");
    const hidden = () => page.evaluate(() => [...(CSS.highlights.get("look-untyped") ?? [])].reduce((sum, range) => sum + range.toString().length, 0));
    const size = () => said.evaluate((node) => { const b = node.getBoundingClientRect(); return [b.width, b.height]; });
    const [before, still] = [await hidden(), await size()];
    expect(before).toBeGreaterThan(150);
    await page.clock.runFor(200);
    const later = await hidden();
    expect(later).toBeLessThan(before);
    expect(later).toBeGreaterThan(0);
    expect(await size()).toEqual(still);
    await page.clock.runFor(650);
    await expect(said).not.toHaveAttribute("data-typing");
    expect(await hidden()).toBe(0);
    expect(await size()).toEqual(still);
    expect(await said.locator("[data-untyped]").count()).toBe(0);
  });

  test("is shown whole with a click", async ({ page }) => {
    await answers(page);
    await settled(page, "/jobs");
    await talk(page);
    await hold(page);
    await box(page).fill("Why?");
    await box(page).press("Enter");
    const said = page.locator(".zorec .msg:not(.me) .says");
    await expect(said).toHaveAttribute("data-typing");
    await page.mouse.click(5, 5);
    await expect(said).not.toHaveAttribute("data-typing");
  });

  test("stands where the notes on what he does stood", async ({ page }) => {
    let send = () => {};
    const wait = new Promise<void>((done) => { send = done; });
    await page.route("**/api/zorec", async (route) => { await wait; await route.fulfill({ json: answer() }); });
    await settled(page, "/jobs");
    await talk(page);
    await box(page).fill("Why?");
    await box(page).press("Enter");
    const turn = page.locator(".zorec .msg:not(.me)");
    await expect(turn.locator(".zorec-notes")).toContainText("thinking");
    await expect(page.getByTestId("zorec-gesture").locator(".zorec-figure")).toHaveAttribute("data-pose", "thinks");
    await turn.evaluate((node) => { (window as unknown as { turn: Element }).turn = node; });
    const top = (await turn.boundingBox())!.y;
    await page.emulateMedia({ reducedMotion: "reduce" });
    send();
    await expect(turn.locator(".says")).toContainText("Free some room first");
    await expect(turn.locator(".zorec-notes")).toHaveCount(0);
    expect(await turn.evaluate((node) => (window as unknown as { turn: Element }).turn === node)).toBe(true);
    // The log follows its end, so the place is compared only when nothing had to scroll.
    expect(Math.abs((await turn.boundingBox())!.y - top)).toBeLessThanOrEqual(1);
  });

  test("of an earlier visit is there at once and is not typed again", async ({ page }) => {
    await answers(page, "Everything is fine.");
    await settled(page, "/jobs");
    await talk(page);
    await box(page).fill("How is it?");
    await box(page).press("Enter");
    await expect(page.locator(".zorec .says")).toContainText("Everything is fine.");
    await page.keyboard.press("Escape");
    await talk(page);
    await expect(page.locator(".zorec .says")).toBeVisible();
    await expect(page.locator(".zorec .says")).not.toHaveAttribute("data-typing");
  });
});

test("on a phone a job he prepared is in view with its approval, though it arrives after the answer", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/zorec", (route) => route.fulfill({ json: { ...answer(), actions: [{ title: "Restart Sensors", action: "workload.power", params: { workload: "sensors", action: "restart" } }] } }));
  const job = { id: "d3job", title: "Restart Sensors", state: "awaiting_approval", steps: [{ title: "Restart Sensors", effect: "Restart Sensors", state: "pending" }], log: [] };
  // The job is not kept in the demo, which other tests share.
  await page.route("**/api/jobs", (route) => (route.request().method() === "POST" ? route.fulfill({ json: job }) : route.continue()));
  await page.route("**/api/jobs/d3job", (route) => route.fulfill({ json: { job } }));
  await settled(page, "/jobs");
  await talk(page);
  await page.locator(".zorec").getByRole("button", { name: "Change", exact: true }).click();
  await box(page).fill("Restart Sensors");
  await box(page).press("Enter");
  await page.locator(".zorec .msg .chips").getByRole("button", { name: "Restart Sensors" }).click();
  await expect(page.getByTestId("zorec-job").getByRole("button", { name: "Approve and run" })).toBeInViewport({ ratio: 1 });
});

test.describe("movement without end", () => {
  const endless = (page: Page) => page.evaluate(() => document.getAnimations().filter((a) => a.effect?.getComputedTiming().iterations === Infinity)
    .map((a) => ({ inside: Boolean(((a.effect as KeyframeEffect).target as Element).closest(".zorec-figure")), state: a.playState })));

  test("is only in his figure, and stands still while nobody sees the page", async ({ page }) => {
    await settled(page, "/jobs");
    await talk(page);
    const running = await endless(page);
    expect(running.length).toBeGreaterThan(0);
    expect(running.filter((a) => !a.inside)).toEqual([]);
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect((await endless(page)).filter((a) => a.state !== "paused")).toEqual([]);
  });

  test("is not there with less movement asked for, and the answer is whole at once", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await answers(page);
    await settled(page, "/jobs");
    await talk(page);
    await box(page).fill("Why?");
    await box(page).press("Enter");
    await expect(page.locator(".zorec .says")).toContainText("arrive by themselves.");
    await expect(page.locator(".zorec .says")).not.toHaveAttribute("data-typing");
    expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  });
});

for (const colorScheme of ["light", "dark"] as const)
  test(`his window has no accessibility violations (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    await answers(page);
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await settled(page, "/jobs");
      await talk(page);
      await box(page).fill("Why?");
      await box(page).press("Enter");
      await expect(page.locator(".zorec .says").first()).toBeVisible();
      expect(await violations(page)).toEqual([]);
      await page.keyboard.press("Escape");
    }
  });
