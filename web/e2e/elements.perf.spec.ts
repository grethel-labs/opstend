import { expect, test, type CDPSession, type Page } from "@playwright/test";
import { room } from "./speed";

// The budgets of docs/design-element-system.md (section 7) and docs/design-look.md (section
// 13), on the test page of the demo with 5,000 elements, the processor slowed four times
// through the debugging protocol. Real pages are measured here too once they are elements.
//
// A budget holds for the 95th percentile of 50 runs. The clock of the browser moves in
// steps of 0.1 ms and the slowed processor pauses for longer than that, so what is shorter is
// measured as many calls at once: a single call of a millisecond took twice as long or not, as
// the pauses fell. A busy machine only
// ever lengthens a time, so the runs are done three times and the quietest time counts.
//
// The budgets are those of the design, for a machine that does `reference` in REFERENCE
// milliseconds. That is fixed work without the document and without our code, timed between
// the measurements. On a slower machine each budget grows by as much as `reference` takes
// longer; on a faster one it stays. So a slow runner alone is no failure, slower code is:
// the last test proves it with versions made slow on purpose. JSON has a reference of its own
// (a fixed text of the same form), because a runner is slower at it by another factor than at arithmetic.
// Where the budgets block and where only a collapse does is decided in speed.ts.
const ELEMENTS = 5_000;
const RUNS = 50;
const ROUNDS = 3;
// Three rounds on a slowed processor take longer than a test usually may; no budget depends on it.
test.describe.configure({ timeout: 180_000 });

/** What the references take on the machine the budgets were set on, slowed four times. */
const REFERENCE = { arithmetic: 10, json: 1.9 };
type Work = keyof typeof REFERENCE;
/** Each reference in the middle of ten runs on the page at rest, before anything is measured. */
let atRest: Record<Work, number>;
const ROOM = room(process.env);

declare const reference: () => number; // in the browser: does the arithmetic, gives its time
declare const jsonReference: () => number; // the same for the fixed JSON
declare const page: NonNullable<Window["page"]>; // in the browser

async function open(tab: Page): Promise<CDPSession> {
  await tab.goto("/#/demo/elements");
  await tab.locator("main.ed").waitFor();
  await tab.evaluate(() => page.ready());
  const cdp = await tab.context().newCDPSession(tab);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  atRest = await tab.evaluate((entries) => {
    // Only arithmetic, long enough that the pauses of the slowed processor even out. Work with
    // objects was tried: its time doubled from one test to the next on the same machine. Many
    // calls of a short loop, not one long loop: the browser left that one half optimised in
    // some tests, and it took four times as long there.
    const step = (from: number) => {
      let n = from;
      for (let i = 0; i < 1_000; i++) n = (Math.imul(n ^ (n >>> 15), 1103515245) + i) | 0;
      return n;
    };
    const work = () => {
      let n = 1;
      for (let i = 0; i < 2_000; i++) n = step(n);
      return n;
    };
    // As many entries as are measured, in the form the design gives them, after the rest of the
    // page. Names put together from parts ("important circle") are written on a slower way by
    // the browser, but only from 13 characters on; seven of these here are, as on the page.
    const entry = (parent: string, i: number, name: string) => ({ id: `${parent}/${i}`, parent, kind: "fact", name, marks: [], actions: [], value: String(i) });
    const joined = ["important", "edited", "missing", "problem", "new", "done"].flatMap((kind) => ["box", "pill", "circle", "row"].map((shape) => `${kind} ${shape}`));
    const fixed = [
      ...Array.from({ length: 104 }, (_, i) => entry("rest", i, joined[i] ?? "Guest")),
      ...Array.from({ length: entries }, (_, i) => entry("many", i, "Fact")),
    ];
    let kept = 0; // read, so that the work is not left out
    const timed = (job: () => number) => () => { const start = performance.now(); kept ^= job(); return performance.now() - start; };
    const [reference, jsonReference] = [timed(work), timed(() => JSON.stringify(fixed).length)];
    Object.assign(window, { reference, jsonReference, referenceKept: () => kept });
    const middle = (job: () => number) => {
      for (let i = 0; i < 20; i++) job();
      return Array.from({ length: 10 }, job).sort((a, b) => a - b)[5];
    };
    return { arithmetic: middle(reference), json: middle(jsonReference) };
  }, ELEMENTS);
  return cdp;
}

/** How long the main thread has worked so far, in milliseconds. */
async function clock(cdp: CDPSession) {
  await cdp.send("Performance.enable");
  return async () => (await cdp.send("Performance.getMetrics")).metrics.find((m) => m.name === "TaskDuration")!.value * 1000;
}

const middleOf = (sorted: number[]) => sorted[Math.floor(sorted.length / 2)];
const inRounds = (times: number[]) => {
  const size = times.length / ROUNDS;
  return Array.from({ length: ROUNDS }, (_, i) => times.slice(i * size, (i + 1) * size).sort((a, b) => a - b));
};

/** The middle and the 95th percentile of the quietest round, against the budget for this
 * machine. The quietest round of the reference counts too, or the page at rest if that was faster,
 * so a disturbance widens no budget. */
function judge(times: number[], references: number[], budget: number, work: Work = "arithmetic") {
  const high95 = (sorted: number[]) => sorted[Math.ceil(sorted.length * 0.95) - 1];
  const [sorted] = inRounds(times).sort((a, b) => high95(a) - high95(b));
  const took = Math.min(atRest[work], ...inRounds(references).map(middleOf));
  const slower = Math.max(1, took / REFERENCE[work]);
  return { middle: middleOf(sorted), high: high95(sorted), took, slower, allowed: budget * slower };
}

/** Judge a time and keep it in the report. */
function measured(name: string, times: number[], references: number[], budget: number, work: Work = "arithmetic") {
  const { middle, high, took, slower, allowed } = judge(times, references, budget, work);
  const text = `${name}: median ${middle.toFixed(3)} ms, 95th percentile ${high.toFixed(3)} ms, budget ${budget} ms; reference ${took.toFixed(2)} ms, machine ${slower.toFixed(2)} times slower: ${allowed.toFixed(3)} ms${high > allowed ? ", OVER" : ""}`;
  console.log(text);
  test.info().annotations.push({ type: "speed", description: text });
  expect.soft(high, name).toBeLessThanOrEqual(allowed * ROOM);
  return high;
}

test("the index of 5,000 elements", async ({ page: tab }) => {
  await open(tab);
  const times = await tab.evaluate(([count, runs]) => {
    window.elementsDemo!.mount(count, "elements");
    const take = (work: () => void, times = 1) => { const start = performance.now(); for (let i = 0; i < times; i++) work(); return (performance.now() - start) / times; };
    const out = { changed: [] as number[], kept: [] as number[], json: [] as number[], find: [] as number[], reference: [] as number[], jsonReference: [] as number[] };
    page.index();
    for (let i = 0; i < runs; i++) {
      out.reference.push(reference());
      out.jsonReference.push(jsonReference());
      // Ten changes, the index after each: a single one is so short that it took twice as long
      // or not, as the pauses of the slowed processor happened to fall.
      let sum = 0;
      for (let j = 0; j < 10; j++) {
        page.mark(`many/${10 * i + j}`, j % 2 ? "new" : "done");
        sum += take(() => page.index());
      }
      out.changed.push(sum / 10);
      out.kept.push(take(() => page.index(), 100));
      out.json.push(take(() => JSON.stringify(page.index()), 5));
      out.find.push(take(() => page.find(`many/${(i * 97) % count}`), 1000));
    }
    if (page.index().length < count) throw new Error("the elements are not in the index");
    return out;
  }, [ELEMENTS, RUNS * ROUNDS]);
  measured("index after a change", times.changed, times.reference, 3);
  measured("index unchanged", times.kept, times.reference, 0.1);
  measured("index as JSON", times.json, times.jsonReference, 5, "json");
  measured("find", times.find, times.reference, 0.01);
});

test("marking one element and 500, without a render of React", async ({ page: tab }) => {
  await open(tab);
  const times = await tab.evaluate(async ([count, runs]) => {
    window.elementsDemo!.mount(count, "elements");
    const frame = () => new Promise(requestAnimationFrame);
    const before = window.elementsDemo!.renders;
    const [one, many, references] = [[] as number[], [] as number[], [] as number[]];
    for (let i = 0; i < runs; i++) {
      references.push(reference());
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
    return { one, many, references, renders: window.elementsDemo!.renders - before };
  }, [ELEMENTS, RUNS * ROUNDS]);
  measured("mark one element", times.one, times.references, 0.5);
  measured("mark 500 elements", times.many, times.references, 8);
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
  expect(share, "percent on top of drawing").toBeLessThanOrEqual(15 * ROOM);
});

test("the pen: a shape for the first time and from the cache", async ({ page: tab }) => {
  await open(tab);
  const [first, again, references] = await tab.evaluate((runs) => {
    const { pen } = window.elementsDemo!;
    const times = [[], [], []] as number[][];
    const fills = [undefined, "solid", "hachure", "zigzag"] as const;
    // Four sizes nobody drew yet at once, 50 times: a button, a chip, a field and a card.
    for (let i = 0; i < runs; i++) {
      const all = () => { pen("box", 90 + i, 44, { fill: fills[i % 4], seed: 1 }); pen("pill", 80 + i, 33, { fill: fills[i % 4], seed: 2 }); pen("box", 261 + i, 45, { seed: 3 }); pen("box", 600 + i, 300, { fill: "solid", seed: 4 }); };
      times[2].push(reference());
      let start = performance.now();
      all();
      times[0].push((performance.now() - start) / 4);
      start = performance.now();
      for (let j = 0; j < 100; j++) all();
      times[1].push((performance.now() - start) / 400);
    }
    return times;
  }, RUNS * ROUNDS);
  const drawn = measured("a shape for the first time", first, references, 1);
  const kept = measured("the same shape again", again, references, 0.05);
  expect(drawn, "drawing takes many times as long as the cache").toBeGreaterThan(10 * kept);
});

test("150 outlines add little to the first paint of a page", async ({ page: tab }) => {
  const cdp = await open(tab);
  const busy = await clock(cdp);
  const [added, references] = [[] as number[], [] as number[]];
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
  for (let i = 0; i < 20 * ROUNDS; i++) {
    references.push(await tab.evaluate(() => reference()));
    added.push(-(await show("boxes")) + (await show("drawn")));
  }
  measured("150 outlines on top of the page", added, references, 50);
});

// The slow versions take many times their budget, so a few runs show it, and every one of them has
// to be over it, not only the 95th percentile. As many runs as above took longer than the test may
// on a slow runner.
const SLOW_RUNS = 3;

test("code made slow on purpose goes over its budget on any machine", async ({ page: tab }) => {
  await open(tab);
  const times = await tab.evaluate(([count, runs]) => {
    window.elementsDemo!.mount(count, "elements");
    const { pen } = window.elementsDemo!;
    const { register } = page as unknown as { register: { flat: unknown; items: Map<string, { entry: unknown }>; families: Map<string | null, { settled: number }> } };
    const out = { flat: [] as number[], entries: [] as number[], layout: [] as number[], pen: [] as number[], json: [] as number[], kept: [] as number[], reference: [] as number[], jsonReference: [] as number[] };
    const take = (to: number[], times: number, work: (i: number) => void) => { const start = performance.now(); for (let i = 0; i < times; i++) work(i); to.push((performance.now() - start) / times); };
    // The four shapes the budget is measured with, `n` pixels wider: a size nobody drew yet.
    const fills = [undefined, "solid", "hachure", "zigzag"] as const;
    const shapes = [
      (n: number) => pen("box", 90 + n, 44, { fill: fills[n % 4], seed: 1 }),
      (n: number) => pen("pill", 80 + n, 33, { fill: fills[n % 4], seed: 2 }),
      (n: number) => pen("box", 261 + n, 45, { seed: 3 }),
      (n: number) => pen("box", 600 + n, 300, { fill: "solid", seed: 4 }),
    ];
    for (let i = 0; i < runs; i++) {
      out.reference.push(reference());
      out.jsonReference.push(jsonReference());
      take(out.flat, 1, () => { register.flat = null; page.index(); });
      take(out.entries, 1, () => { register.flat = null; for (const item of register.items.values()) item.entry = null; for (const family of register.families.values()) family.settled = 0; page.index(); });
      take(out.kept, 100, () => page.index());
      const swollen = page.index().map((entry) => ({ ...entry, above: page.find("many"), details: { ...entry, help: `What ${entry.id} is for. `.repeat(8), before: { ...entry }, after: { ...entry } } }));
      take(out.json, 1, () => JSON.stringify(swollen));
      take(out.layout, 20, (j) => { page.mark(`many/${j}`, "important", "Look here."); document.body.getBoundingClientRect(); });
      page.clear("zorec");
      take(out.pen, 100, (j) => shapes[j % 4](25 * i + (j >> 2)));
    }
    return out;
  }, [ELEMENTS, SLOW_RUNS * ROUNDS]);
  for (const [name, slow, budget, work] of [
    ["index unchanged, without keeping it", times.flat, 0.1],
    ["index after a change, without keeping the entries and their order", times.entries, 3],
    ["mark one element, asking for the layout each time", times.layout, 0.5],
    ["the same shape again, without the cache", times.pen, 0.05],
    ["index as JSON, with swollen entries", times.json, 5, "json"],
  ] as const) {
    const quickest = Math.min(...slow);
    const { allowed } = judge(slow, work ? times.jsonReference : times.reference, budget, work);
    console.log(`made slow: ${name}: quickest ${quickest.toFixed(3)} ms, allowed ${allowed.toFixed(3)} ms`);
    expect.soft(quickest, name).toBeGreaterThan(allowed);
  }
  // The same on every machine: both times come from this run.
  expect(Math.min(...times.flat), "building the index takes many times as long as having it").toBeGreaterThan(10 * judge(times.kept, times.reference, 0.1).high);
});
