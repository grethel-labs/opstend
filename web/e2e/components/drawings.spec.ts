import { expect, test, type Page } from "@playwright/test";
import { sticksOut, violations } from "../pages";

declare const page: NonNullable<Window["page"]>; // in the browser

async function open(tab: Page) {
  await tab.goto("/#/demo/drawings");
  await tab.locator("main.ed-parts").waitFor();
  await tab.evaluate(() => page.ready());
}

test("each says in one sentence what it shows; with a link in it it is a group, or the link could not be reached", async ({ page: tab }) => {
  await open(tab);
  await expect(tab.getByRole("img", { name: "The job was previewed and approved by Anna, runs now and is checked at the end" })).toBeVisible();
  await expect(tab.getByRole("img", { name: /^Restarted by OpsTend today/ })).toBeVisible();
  const flow = tab.getByRole("group", { name: /^Two sensors send to the MQTT Broker/ });
  await expect(flow.getByRole("link", { name: "MQTT Broker" })).toBeVisible();
  expect(await tab.evaluate(() => page.find("flows/broker")?.actions)).toEqual([{ name: "open", effect: "look" }]);
  await flow.getByRole("link", { name: "MQTT Broker" }).click();
  await expect(tab).toHaveURL(/#\/apps\/mqtt-broker$/);
});

test("how far something is: counted, never full before the end, and nothing wrong with nothing", async ({ page: tab }) => {
  await open(tab);
  const seen = (name: string) => tab.getByRole("img", { name }).evaluate((node) => ({ all: node.querySelectorAll("i").length, on: node.querySelectorAll(".on").length }));
  expect(await seen("Steps: 2 of 4 done")).toEqual({ all: 4, on: 2 });
  expect(await seen("Machines: 3 of 9 done"), "too many stations for a phone become strokes").toEqual({ all: 9, on: 3 });
  expect(await seen("Files: 7 of 10 done")).toEqual({ all: 10, on: 7 });
  expect(await seen("Rows: 999 of 1000 done")).toEqual({ all: 24, on: 23 });
  await expect(tab.getByRole("img", { name: "Nothing: 0 of 0 done" })).toHaveCount(1);
});

test("where there is room it runs to the right, on a phone downwards, with the same things in it", async ({ page: tab }) => {
  await open(tab);
  const flow = tab.locator(".flow").first();
  const run = () => flow.evaluate((node) => {
    const boxes = [...node.querySelectorAll(".flow-stage")].map((stage) => stage.getBoundingClientRect());
    const shown = (way: string) => [...node.querySelectorAll(way)].filter((arrow) => arrow.getClientRects().length).length;
    return { right: boxes[1].left >= boxes[0].right, down: boxes[1].top >= boxes[0].bottom, arrows: [shown(".flow-right"), shown(".flow-down")], text: node.textContent };
  });
  const wide = await run();
  expect(wide).toMatchObject({ right: true, down: false, arrows: [2, 0] });
  await tab.setViewportSize({ width: 390, height: 844 });
  await expect.poll(run).toEqual({ right: false, down: true, arrows: [0, 2], text: wide.text });
  await expect(flow.locator(".flow-down svg.pen").first()).toBeAttached();
});

for (const scheme of ["light", "dark"] as const)
  for (const width of [390, 1440])
    test(`no accessibility violations and nothing sticks out (${scheme}, ${width} px)`, async ({ page: tab }) => {
      await tab.setViewportSize({ width, height: 844 });
      await tab.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await open(tab);
      expect(await violations(tab)).toEqual([]);
      expect(await sticksOut(tab)).toEqual({ overflow: 0, out: [] });
    });

test("in forced colours boxes have borders and arrows are written", async ({ page: tab, browserName }) => {
  test.skip(browserName === "webkit", "WebKit has no forced colours");
  await tab.emulateMedia({ forcedColors: "active" });
  await open(tab);
  await expect(tab.locator(".pen")).toHaveCount(0);
  await expect(tab.locator(".drawn-box").first()).toHaveCSS("border-top-width", "1px");
  expect(await tab.locator(".flow-right").first().evaluate((node) => getComputedStyle(node, "::after").content)).toBe('"→"');
});
