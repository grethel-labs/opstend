// Loading again what a page shows. Live events come in bursts (several a second while
// jobs run), and every open page used to load its data again after each: on a big
// fleet or a slow link that is a steady stream of requests, each queued behind the
// last. A Reloader loads at most once per `gap` for live changes, never starts a second
// request while one is running, and a change that arrives meanwhile leads to exactly
// one load afterwards. A person's own action loads again at once.

export type Clock = {
  now(): number;
  later(run: () => void, ms: number): unknown;
  cancel(handle: unknown): void;
};

const browserClock: Clock = {
  now: () => Date.now(),
  later: (run, ms) => window.setTimeout(run, ms),
  cancel: (handle) => window.clearTimeout(handle as number),
};

export const GAP_MS = 1000;

export class Reloader {
  private running = false;
  // What arrived while a request was running: nothing, a live change, or a person's action.
  private wanted: "none" | "change" | "now" = "none";
  private timer: unknown = null;
  private last = Number.NEGATIVE_INFINITY;
  private stopped = false;

  constructor(
    private readonly load: () => Promise<unknown>,
    private readonly gap = GAP_MS,
    private readonly clock: Clock = browserClock,
  ) {}

  /** Something changed (a live event): load again, at once when the last load is a gap
   * ago, else when it is. */
  change() {
    if (this.stopped) return;
    if (this.running) {
      if (this.wanted === "none") this.wanted = "change";
      return;
    }
    this.plan();
  }

  /** A person's own action: load again at once. A request under way may have started
   * before the action, so one more follows it. */
  now() {
    if (this.stopped) return;
    if (this.running) {
      this.wanted = "now";
      return;
    }
    this.cancel();
    this.start();
  }

  /** The page is gone: nothing more is loaded. */
  stop() {
    this.stopped = true;
    this.cancel();
  }

  private plan() {
    if (this.timer !== null) return; // one load is planned already
    const wait = Math.max(0, this.last + this.gap - this.clock.now());
    this.timer = this.clock.later(() => {
      this.timer = null;
      this.start();
    }, wait);
  }

  private cancel() {
    if (this.timer === null) return;
    this.clock.cancel(this.timer);
    this.timer = null;
  }

  private start() {
    this.running = true;
    this.last = this.clock.now();
    const done = () => {
      this.running = false;
      if (this.stopped) return;
      const wanted = this.wanted;
      this.wanted = "none";
      if (wanted === "now") this.start();
      else if (wanted === "change") this.plan();
    };
    let loading: Promise<unknown>;
    try {
      loading = this.load();
    } catch (e) {
      loading = Promise.reject(e);
    }
    loading.then(done, done);
  }
}
