// Loading again what a page shows. Live events come in bursts (several a second while
// jobs run), and every open page used to load its data again after each: on a big
// fleet or a slow link that is a steady stream of requests, each queued behind the
// last. A Reloader loads at most once per `gap` for live changes, never starts a second
// request while one is running, and a change that arrives meanwhile leads to exactly
// one load afterwards. A person's own action loads again at once. A request that is not
// answered within `STALL_MS` no longer holds back the next one: a browser can wait
// minutes for an answer that is lost (a phone changes networks, a node dies under it),
// and the page must not stand still that long.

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
export const STALL_MS = 10_000;

export class Reloader {
  private running = false;
  // What arrived while a request was running: nothing, a live change, or a person's action.
  private wanted: "none" | "change" | "now" = "none";
  private timer: unknown = null;
  private last = Number.NEGATIVE_INFINITY;
  private stopped = false;
  // The number of the request under way, and of the newest one that was answered.
  private started = 0;
  private answered = 0;
  private stall: unknown = null;

  constructor(
    // `latest()` says, when the answer is in, whether it is still the newest one; an
    // answer that comes after that of a later request is old and must not be shown.
    private readonly load: (latest: () => boolean) => Promise<unknown>,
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
    this.clock.cancel(this.stall);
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
    const mine = ++this.started;
    const done = () => {
      // Given up on, and another request has started since: that one decides now.
      if (!this.running || mine !== this.started) return;
      this.running = false;
      this.clock.cancel(this.stall);
      if (this.stopped) return;
      const wanted = this.wanted;
      this.wanted = "none";
      if (wanted === "now") this.start();
      else if (wanted === "change") this.plan();
    };
    const latest = () => {
      if (mine < this.answered) return false;
      this.answered = mine;
      return true;
    };
    this.stall = this.clock.later(done, STALL_MS);
    let loading: Promise<unknown>;
    try {
      loading = this.load(latest);
    } catch (e) {
      loading = Promise.reject(e);
    }
    loading.then(done, done);
  }
}
