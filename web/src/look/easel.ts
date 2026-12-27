// Decides when something is drawn: at the real size of its element, near the screen, in a
// frame and in small batches, never while React renders. One observer for all sizes and one
// for what is near. Until something is drawn (or when too much is on the page) the plain
// CSS border of the same colour stands.
import { markup, type Path } from "./pen";

/** How much of one frame the pen may take, in milliseconds. */
const FRAME = 6;
const NEAR = "300px";
const SVG = "http://www.w3.org/2000/svg";

/** Drawings that share a limit: how many of them are drawn at once at most. */
export interface Budget {
  limit: number;
  used: number;
}

export interface Drawing {
  /** The drawing fills this element and is its only child. */
  on: HTMLElement;
  budget: Budget;
  /** What to draw for a size, or its SVG text. */
  paths: (width: number, height: number) => readonly Path[] | string;
  /** Told when the drawing stands and when the CSS border has to come back. */
  drawn: (stands: boolean) => void;
}

/** `near` is null until the browser has said whether the element is near the screen. */
type Job = Drawing & { width: number; height: number; near: boolean | null; dirty: boolean; svg: SVGElement | null;
  /** The observer whose answers about this element count. */
  by: IntersectionObserver };

const jobs = new Map<Element, Job>();
/** Near the screen, not drawn, and no place left. */
const waiting = new Set<Job>();
const wanted = new Set<Job>();
let sizes: ResizeObserver | null = null;
let nearby: IntersectionObserver | null = null;
let frame = 0;
const forced = typeof matchMedia === "undefined" ? null : matchMedia("(forced-colors: active)");

/** Keep something drawn until the returned function is called. */
export function hang(drawing: Drawing): () => void {
  start();
  const job: Job = { ...drawing, width: 0, height: 0, near: null, dirty: true, svg: null, by: nearby! };
  jobs.set(job.on, job);
  sizes!.observe(job.on);
  nearby!.observe(job.on);
  return () => {
    jobs.delete(job.on);
    sizes!.unobserve(job.on);
    job.by.unobserve(job.on);
    wanted.delete(job);
    waiting.delete(job);
    down(job);
  };
}

/** Whether something near the screen may still be about to be drawn: the browser has not yet
 * said what is near, or a frame of the pen is to come. What waits for a free place does not count. */
export function inking(): boolean {
  if (forced?.matches) return false;
  if (wanted.size > 0) return true;
  for (const job of jobs.values()) if (job.near === null) return true;
  return false;
}

/** What stands in `box` has just come into the page: whether it is near the screen is asked
 * anew, so that `inking` waits for the answer instead of the one given while it was away. */
export function askAgain(box: Element) {
  // A new observer asks: an answer the old one has already made about what was not drawn may
  // still be on its way (`unobserve` does not take it back), and it no longer counts.
  let anew: IntersectionObserver | null = null;
  for (const job of jobs.values()) {
    if (!box.contains(job.on)) continue;
    job.near = null;
    job.by.unobserve(job.on);
    job.by = anew ??= watcher();
    anew.observe(job.on);
  }
}

function start() {
  if (sizes) return;
  sizes = new ResizeObserver((entries) => {
    for (const { target, borderBoxSize } of entries) {
      const job = jobs.get(target);
      const [width, height] = [Math.round(borderBoxSize[0].inlineSize), Math.round(borderBoxSize[0].blockSize)];
      if (!job || (width === job.width && height === job.height)) continue;
      Object.assign(job, { width, height, dirty: true });
      // Out of sight it is not drawn anew, so the old drawing goes: stretched to the new size
      // its strokes would reach far beyond the page. The CSS border stands until it is near.
      if (job.near === false) down(job);
      else want(job);
    }
  });
  nearby = watcher();
  // In forced colours there is no pen: plain borders in the colours of the system.
  forced!.addEventListener("change", () => {
    for (const job of jobs.values()) if (forced!.matches) down(job); else want(job);
  });
}

function watcher(): IntersectionObserver {
  return new IntersectionObserver((entries, observer) => {
    for (const { target, isIntersecting } of entries) {
      const job = jobs.get(target);
      if (!job || job.by !== observer) continue;
      job.near = isIntersecting;
      if (isIntersecting) want(job);
      else {
        waiting.delete(job);
        // Far away while room is short: its place goes to something a person sees.
        if (job.budget.used > job.budget.limit / 2) down(job);
      }
    }
  }, { rootMargin: NEAR });
}

function want(job: Job) {
  if (!job.near || forced!.matches) return;
  wanted.add(job);
  frame ||= requestAnimationFrame(work);
}

function work() {
  frame = 0;
  const end = performance.now() + FRAME;
  for (const job of wanted) {
    if (performance.now() > end) {
      frame = requestAnimationFrame(work);
      return;
    }
    wanted.delete(job);
    up(job);
  }
}

function up(job: Job) {
  const { budget, width, height } = job;
  if (!job.dirty || width === 0 || height === 0) return;
  if (!job.svg) {
    if (budget.used >= budget.limit) {
      waiting.add(job);
      return;
    }
    budget.used++;
    job.svg = document.createElementNS(SVG, "svg");
    job.svg.setAttribute("class", "pen");
    job.svg.setAttribute("focusable", "false");
    job.svg.setAttribute("preserveAspectRatio", "none");
    job.on.append(job.svg);
    job.drawn(true);
  }
  const paths = job.paths(width, height);
  // Until it is drawn anew it goes with its element, so an old size never stands beyond it.
  job.svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  job.svg.innerHTML = typeof paths === "string" ? paths : markup(paths);
  job.dirty = false;
}

function down(job: Job) {
  if (!job.svg) return;
  job.svg.remove();
  job.svg = null;
  job.dirty = true;
  job.budget.used--;
  job.drawn(false);
  for (const next of waiting) if (next.budget === job.budget) {
    waiting.delete(next);
    want(next);
    return;
  }
}
