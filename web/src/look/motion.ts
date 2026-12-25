// What comes in and what goes out. The times, the curves and every movement are in
// motion.css; here is only when they apply.

/** Above this many elements in the document pages and tabs change without a movement. */
export const TOO_MANY = 6000;
/** `--t-fast` and the longest movement with its delay, in milliseconds. */
const OUT = 120;
const IN = 600;

/** The parts that can come in; each has its movement in motion.css. */
export type Entering = "page" | "tab" | "sheet" | "window" | "band" | "note" | "toast" | "pose" | "ground" | "marks";

/** A sentence that is typed: per character, and within what times whatever its length. */
const LETTER = 9;
const TYPED = { least: 400, most: 800 };

/** How long typing takes; what is added to a sentence that is being typed keeps no one waiting
 * longer than a sentence of its own length does. */
export const typingTime = (letters: number, more = false) => Math.min(TYPED.most, Math.max(more ? 0 : TYPED.least, letters * LETTER));

const still = typeof matchMedia === "undefined" ? null : matchMedia("(prefers-reduced-motion: reduce)");
// Asked once and then told: reading `matches` can make the browser work out the styles first.
let less = still?.matches ?? true;
still?.addEventListener("change", () => { less = still.matches; });
const timers = new WeakMap<Element, ReturnType<typeof setTimeout>>();
/** What each part is, for going out: `data-enter` is taken off again soon after it came. */
const kinds = new WeakMap<Element, Entering>();

/** Whether the person asked the system for less movement. */
export const reduced = () => less;

/** Let `root` come in. Returns whether it moves. */
export function enter(root: HTMLElement, what: Entering): boolean {
  kinds.set(root, what); // also when it does not move now: it may move when it goes
  if (reduced() || document.hidden) return false;
  if ((what === "page" || what === "tab") && document.getElementsByTagName("*").length > TOO_MANY) return false;
  clearTimeout(timers.get(root));
  root.dataset.enter = what;
  timers.set(root, setTimeout(() => delete root.dataset.enter, IN));
  return true;
}

/** Let `node` go out; remove it when the promise is there. It takes no clicks meanwhile. */
export function leave(node: HTMLElement): Promise<void> {
  if (reduced() || document.hidden) return Promise.resolve();
  clearTimeout(timers.get(node));
  node.dataset.leave = kinds.get(node) ?? "";
  delete node.dataset.enter;
  return new Promise((done) => setTimeout(done, OUT));
}

/** Loops stand still while nobody can see the page. */
export function pauseWhileHidden(): () => void {
  const apply = () => document.documentElement.toggleAttribute("data-paused", document.hidden);
  apply();
  document.addEventListener("visibilitychange", apply);
  return () => document.removeEventListener("visibilitychange", apply);
}
