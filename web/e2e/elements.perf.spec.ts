import { expect, test, type CDPSession, type Page } from "@playwright/test";

// The budgets of docs/design-element-system.md (section 7) and docs/design-look.md (section
// 13), on the test page of the demo with 5,000 elements, the processor slowed four times
// through the debugging protocol. Real pages are measured here too once they are elements.
//
// A budget holds for the 95th percentile of 50 runs. The clock of the browser moves in
// steps of 0.1 ms and the slowed processor pauses for longer than that, so what is shorter is
// measured as many calls at once. A busy machine only
// ever lengthens a time, so the runs are done three times and the quietest time counts.
const ELEMENTS = 5_000;
const RUNS = 50;
const ROUNDS = 3;
// Three rounds on a slowed processor take longer than a test usually may; no budget depends on it.
test.describe.configure({ timeout: 180_000 });

declare const page: NonNullable<Window["page"]>; // in the browser

async function open(tab: Page): Promise<CDPSession> {
  await tab.goto("/#/demo/elements");
  await tab.locator("main.ed").waitFor();
  await tab.evaluate(() => page.ready());
  const cdp = await tab.context().newCDPSession(tab);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  return cdp;
}

/** How long the main thread has worked so far, in milliseconds. */
async function clock(cdp: CDPSession) {
  await cdp.send("Performance.enable");
  return async () => (await cdp.send("Performance.getMetrics")).metrics.find((m) => m.name === "TaskDuration")!.value * 1000;
}

/** The middle and the 95th percentile of the quietest round, kept in the report. */
function measured(name: string, times: number[], budget: number) {
  const size = times.length / ROUNDS;
  const rounds = Array.from({ length: ROUNDS }, (_, i) => times.slice(i * size, (i + 1) * size).sort((a, b) => a - b));
  const high95 = (sorted: number[]) => sorted[Math.ceil(sorted.length * 0.95) - 1];
  const [sorted] = rounds.sort((a, b) => high95(a) - high95(b));
  const [middle, high] = [sorted[Math.floor(sorted.length / 2)], high95(sorted)];
  const text = `${name}: median ${middle.toFixed(3)} ms, 95th percentile ${high.toFixed(3)} ms, budget ${budget} ms`;
  console.log(text);
  test.info().annotations.push({ type: "speed", description: text });
  expect.soft(high, name).toBeLessThanOrEqual(budget);
}

test("the index of 5,000 elements", async ({ page: tab }) => {
  await open(tab);
  const times = await tab.evaluate(([count, runs]) => {
    window.elementsDemo!.mount(count, "elements");
    const take = (work: () => void, times = 1) => { const start = performance.now(); for (let i = 0; i < times; i++) work(); return (performance.now() - start) / times; };
    const out = { changed: [] as number[], kept: [] as number[], json: [] as number[], find: [] as number[] };
    page.index();
    for (let i = 0; i < runs; i++) {
      page.mark(`many/${i}`, i % 2 ? "new" : "done");
      out.changed.push(take(() => page.index()));
      out.kept.push(take(() => page.index(), 100));
      out.json.push(take(() => JSON.stringify(page.index())));
      out.find.push(take(() => page.find(`many/${(i * 97) % count}`), 1000));
    }
    if (page.index().length < count) throw new Error("the elements are not in the index");
    return out;
  }, [ELEMENTS, RUNS * ROUNDS]);
  measured("index after a change", times.changed, 3);
  measured("index unchanged", times.kept, 0.1);
  measured("index as JSON", times.json, 5);
  measured("find", times.find, 0.01);
});

test("marking one element and 500, without a render of React", async ({ page: tab }) => {
  await open(tab);
  const times = await tab.evaluate(async ([count, runs]) => {
    window.elementsDemo!.mount(count, "elements");
    const frame = () => new Promise(requestAnimationFrame);
    const before = window.elementsDemo!.renders;
    const [one, many] = [[] as number[], [] as number[]];
    for (let i = 0; i < runs; i++) {
      let start = performance.now();
      for (let j = 0; j < 10; j++) page.mark(`many/${i + 100 * j}`, "important", "Look here.");
      one.push((performance.now() - start) / 10);
      page.clear("zorec");
      await frame();
      start = performance.now();
      for (let j = 0; j < 500; j++) page.mark(`many/${j}`, "important", "Look here.");
      many.push(performance.now() - start);
      if (document.querySelectorAll("[data-mark]").length !== 500) throw new Error("not all are marked");
      await frame();
      page.clear("zorec");
      await frame();
    }
    return { one, many, renders: window.elementsDemo!.renders - before };
  }, [ELEMENTS, RUNS * ROUNDS]);
  measured("mark one element", times.one, 0.5);
  measured("mark 500 elements", times.many, 8);
  expect(times.renders, "renders of React caused by marks").toBe(0);
});

test("entering 5,000 elements costs little on top of drawing them", async ({ page: tab }) => {
  const cdp = await open(tab);
  const busy = await clock(cdp);
  // The same small fact (a name and a value) once plain and once as an element. Drawing is all
  // the browser does until the nodes are on the screen: React, layout, paint.
  const show = async (how: "bare" | "elements") => {
    await tab.evaluate(async () => { window.elementsDemo!.mount(0, "bare"); await new Promise(requestAnimationFrame); });
    const before = await busy();
    await tab.evaluate(async ([count, h]) => {
      window.elementsDemo!.mount(count, h);
      for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame);
    }, [ELEMENTS, how] as const);
    return (await busy()) - before;
  };
  const rounds: { plain: number; entered: number; share: number }[] = [];
  for (let round = 0; round < ROUNDS; round++) {
    const [bare, elements] = [[] as number[], [] as number[]];
    for (let i = 0; i < 8; i++) { bare.push(await show("bare")); elements.push(await show("elements")); }
    const [plain, entered] = [Math.min(...bare), Math.min(...elements)];
    rounds.push({ plain, entered, share: (entered / plain - 1) * 100 });
  }
  const [{ plain, entered, share }] = rounds.sort((a, b) => a.share - b.share);
  const text = `5,000 plain facts ${plain.toFixed(0)} ms, as elements ${entered.toFixed(0)} ms: ${share.toFixed(1)} % more`;
  console.log(text);
  test.info().annotations.push({ type: "speed", description: text });
  expect(share, "percent on top of drawing").toBeLessThanOrEqual(15);
});

test("the pen: a shape for the first time and from the cache", async ({ page: tab }) => {
  await open(tab);
  const [first, again] = await tab.evaluate((runs) => {
    const { pen } = window.elementsDemo!;
    const times = [[], []] as number[][];
    const fills = [undefined, "solid", "hachure", "zigzag"] as const;
    // Four sizes nobody drew yet at once, 50 times: a button, a chip, a field and a card.
    for (let i = 0; i < runs; i++) {
      const all = () => { pen("box", 90 + i, 44, { fill: fills[i % 4], seed: 1 }); pen("pill", 80 + i, 33, { fill: fills[i % 4], seed: 2 }); pen("box", 261 + i, 45, { seed: 3 }); pen("box", 600 + i, 300, { fill: "solid", seed: 4 }); };
      let start = performance.now();
      all();
      times[0].push((performance.now() - start) / 4);
      start = performance.now();
      for (let j = 0; j < 100; j++) all();
      times[1].push((performance.now() - start) / 400);
    }
    return times;
  }, RUNS * ROUNDS);
  measured("a shape for the first time", first, 1);
  measured("the same shape again", again, 0.05);
});

test("150 outlines add little to the first paint of a page", async ({ page: tab }) => {
  const cdp = await open(tab);
  const busy = await clock(cdp);
  const added: number[] = [];
  const show = async (how: "boxes" | "drawn") => {
    await tab.evaluate(() => window.elementsDemo!.mount(0, "bare"));
    const before = await busy();
    await tab.evaluate(async (h) => {
      window.elementsDemo!.mount(150, h);
      document.querySelector('[data-el="many"]')!.scrollIntoView();
      const drawn = () => document.querySelectorAll('[data-el="many"] > span[data-drawn]').length;
      for (let i = 0; i < 12 || (h === "drawn" && drawn() < 150); i++) await new Promise(requestAnimationFrame);
    }, how);
    return (await busy()) - before;
  };
  for (let i = 0; i < 20 * ROUNDS; i++) added.push(-(await show("boxes")) + (await show("drawn")));
  measured("150 outlines on top of the page", added, 50);
});
