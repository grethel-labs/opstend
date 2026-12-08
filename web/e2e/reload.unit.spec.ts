// Unit tests of the Reloader (src/reload.ts), run in Node by the same runner, on a
// clock of their own: at most one load per second for live changes, never two at once,
// exactly one after changes that came meanwhile, and at once for a person's action.
import { expect, test } from "@playwright/test";
import { type Clock, Reloader, STALL_MS } from "../src/reload";

class FakeClock implements Clock {
  t = 0;
  private timers = new Map<number, { at: number; run: () => void }>();
  private next = 1;
  now() {
    return this.t;
  }
  later(run: () => void, ms: number) {
    const id = this.next++;
    this.timers.set(id, { at: this.t + ms, run });
    return id;
  }
  cancel(handle: unknown) {
    this.timers.delete(handle as number);
  }
  /** Move time forward by `ms`, running every timer that comes due, in order. */
  async advance(ms: number) {
    const end = this.t + ms;
    for (;;) {
      const due = [...this.timers.entries()].filter(([, x]) => x.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      this.timers.delete(due[0]);
      this.t = due[1].at;
      due[1].run();
      await settle();
    }
    this.t = end;
    await settle();
  }
}

const settle = () => new Promise((r) => setImmediate(r));

/** A data source whose requests the test answers; it records when they started. */
function source(clock: FakeClock) {
  const started: number[] = [];
  const open: (() => void)[] = [];
  let most = 0;
  const load = () =>
    new Promise<void>((resolve) => {
      started.push(clock.now());
      open.push(resolve);
      most = Math.max(most, open.length);
    });
  return {
    load,
    started,
    get running() {
      return open.length;
    },
    get most() {
      return most;
    },
    async answer() {
      open.shift()?.();
      await settle();
    },
  };
}

test("a change while nothing is loading loads at once", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  clock.t = 5000;
  r.change();
  await clock.advance(0);
  expect(s.started).toEqual([5000]);
});

test("a burst of changes loads once", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  for (let i = 0; i < 10; i++) r.change();
  await clock.advance(0);
  await s.answer();
  await clock.advance(5000);
  expect(s.started).toEqual([0]);
});

test("changes while a request runs lead to exactly one load after it, a gap after the last start", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.change();
  await clock.advance(0);
  await clock.advance(300);
  for (let i = 0; i < 5; i++) r.change();
  expect(s.running).toBe(1);
  await s.answer(); // answered at 300 ms
  await clock.advance(699);
  expect(s.started).toEqual([0]);
  await clock.advance(1);
  expect(s.started).toEqual([0, 1000]);
  await s.answer();
  await clock.advance(10_000);
  expect(s.started).toEqual([0, 1000]);
});

test("a steady stream of changes loads about once a second and never twice at once", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  // Seven events a second for ten seconds, as the demo sends; each request takes 300 ms.
  for (let ms = 0; ms < 10_000; ms += 10) {
    if (ms % 140 === 0) r.change();
    if (s.running && clock.now() - s.started[s.started.length - 1] >= 300) await s.answer();
    await clock.advance(10);
  }
  expect(s.most).toBe(1);
  expect(s.started.length).toBeGreaterThanOrEqual(9);
  expect(s.started.length).toBeLessThanOrEqual(11);
  for (let i = 1; i < s.started.length; i++) expect(s.started[i] - s.started[i - 1]).toBeGreaterThanOrEqual(1000);
});

test("a person's action loads at once, also right after a live load", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.change();
  await clock.advance(0);
  await s.answer();
  await clock.advance(100);
  r.now();
  expect(s.started).toEqual([0, 100]);
});

test("a person's action while a request runs loads again as soon as it is answered", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  await clock.advance(50);
  r.now();
  r.change();
  expect(s.started).toEqual([0]);
  await clock.advance(150);
  await s.answer(); // at 200 ms: the action's load follows at once, not after the gap
  expect(s.started).toEqual([0, 200]);
  await s.answer();
  await clock.advance(5000);
  expect(s.started).toEqual([0, 200]);
});

test("a planned live load gives way to a person's action", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  await s.answer();
  await clock.advance(200);
  r.change(); // planned for 1000 ms
  r.now(); // at 200 ms: at once, and the planned one is dropped
  await s.answer();
  await clock.advance(5000);
  expect(s.started).toEqual([0, 200]);
});

test("a failed request does not stop later loads", async () => {
  const clock = new FakeClock();
  let calls = 0;
  const r = new Reloader(
    () => {
      calls++;
      return calls === 1 ? Promise.reject(new Error("offline")) : Promise.resolve();
    },
    1000,
    clock,
  );
  r.now();
  await clock.advance(0);
  r.change();
  await clock.advance(1000);
  expect(calls).toBe(2);
});

test("nothing loads after the page is gone", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  r.change();
  r.stop();
  await s.answer();
  r.change();
  r.now();
  await clock.advance(5000);
  expect(s.started).toEqual([0]);
});

// A request whose answer never comes (a phone changes networks, a node dies under it)
// must not stop the page from loading for good.
test("a request that is never answered does not stop later loads", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  await clock.advance(200);
  r.change();
  await clock.advance(STALL_MS - 201);
  expect(s.started).toEqual([0]);
  await clock.advance(1);
  expect(s.started).toEqual([0, STALL_MS]);
});

test("a person's action is not lost behind a request that is never answered", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  await clock.advance(200);
  r.now();
  await clock.advance(STALL_MS);
  expect(s.started).toEqual([0, STALL_MS]);
});

test("an answer that comes after a newer one is dropped", async () => {
  const clock = new FakeClock();
  const open: (() => void)[] = [];
  const shown: number[] = [];
  let n = 0;
  const r = new Reloader(
    (latest) => {
      const mine = ++n;
      return new Promise<void>((resolve) => open.push(resolve)).then(() => {
        if (latest()) shown.push(mine);
      });
    },
    1000,
    clock,
  );
  r.now();
  await clock.advance(STALL_MS);
  r.change();
  await clock.advance(0);
  open[1](); // the second request answers first
  await settle();
  open[0](); // the first one at last
  await settle();
  expect(shown).toEqual([2]);
});

test("a late answer does not count as the end of the request that runs now", async () => {
  const clock = new FakeClock();
  const s = source(clock);
  const r = new Reloader(s.load, 1000, clock);
  r.now();
  await clock.advance(STALL_MS);
  r.change();
  await clock.advance(0);
  r.change();
  await s.answer(); // the first, late one
  await clock.advance(2000);
  expect(s.started).toEqual([0, STALL_MS]);
});
