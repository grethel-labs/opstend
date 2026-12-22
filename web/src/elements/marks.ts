// Draws marks on the nodes of the document: one attribute and one underlay per element, as
// its first child. React does not own that node and is not told.
import { hang, type Budget } from "../look/easel";
import { enter } from "../look/motion";
import { seedOf } from "../look/pen";
import { strokes } from "../look/underlay";
import type { Mark, MarkKind, Shape } from "./types";
import { sentence, t } from "./words";
import "../look/marks.css";

/** So many marks are drawn by the pen; what comes on top of them is outlined by CSS. */
const LIMIT = 50;
/** So many marks set at once are drawn in stroke by stroke; more than that are simply there. */
const MOVING = 12;
const DRAWN: Budget = { limit: LIMIT, used: 0 };
/** The word for each kind, in English; the page translates it. */
export const WORDS: Record<MarkKind, string> = {
  important: t("Important"), edited: t("Edited"), missing: t("Missing"), problem: t("Problem"), new: t("New"), done: t("Done"),
};
/** Elements that cannot hold a node. */
const HOLLOW = /^(INPUT|SELECT|TEXTAREA|IMG|VIDEO|CANVAS|IFRAME)$/;

type Shown = { id: string; marks: Mark[]; text: string; under: HTMLElement | null; words: HTMLElement | null; title: boolean; leave: () => void };

const shown = new Map<Element, Shown>();
/** Marked just now; the words and the watching of sizes follow in the next frame. */
const fresh = new Set<Element>();
/** How much of a frame that may take, in milliseconds. */
const FRAME = 6;

/** Show these marks on the node (the first is the one that is drawn), or none. */
export function show(node: Element, id: string, marks: Mark[], say: (text: string) => string) {
  const before = shown.get(node);
  if (!marks.length) {
    if (before) take(node, before);
    return;
  }
  const [{ kind }] = marks;
  const text = marks.map((m) => (m.why ? `${say(WORDS[m.kind])}: ${m.why}` : say(WORDS[m.kind]))).join(" ");
  if (before && before.marks[0].kind === kind) Object.assign(before, { marks, text });
  else {
    before?.leave();
    before?.under?.remove();
    shown.set(node, { id, marks, text, words: before?.words ?? null, title: before?.title ?? false, under: underlay(node, kind), leave: () => undefined });
  }
  node.setAttribute("data-mark", kind);
  if (fresh.add(node).size === 1) requestAnimationFrame(settle);
}

/** What a mark needs besides being seen, a few at a time. */
function settle() {
  const end = performance.now() + FRAME;
  for (const node of fresh) {
    if (performance.now() > end) {
      requestAnimationFrame(settle);
      return;
    }
    fresh.delete(node);
    const mine = shown.get(node);
    if (!mine) continue;
    mine.words ??= sentence();
    mine.words.textContent = mine.text;
    if (mine.under && !watched.has(mine.under)) mine.leave = watch(mine.under, node, mine);
    keep(node);
  }
}

/** Put back what a render of React has taken away: it writes the text and the attributes of its own nodes. */
export function keep(node: Element) {
  const mine = shown.get(node);
  if (!mine) return;
  const { words, under } = mine;
  const told = toldOn(node);
  if (node.getAttribute("data-mark") !== mine.marks[0].kind) node.setAttribute("data-mark", mine.marks[0].kind);
  if (words) {
    const described = told.getAttribute("aria-describedby")?.split(/\s+/) ?? [];
    if (!described.includes(words.id)) told.setAttribute("aria-describedby", [...described, words.id].join(" ").trim());
    if (mine.title || !node.hasAttribute("title")) {
      mine.title = true;
      if (node.getAttribute("title") !== mine.text) node.setAttribute("title", mine.text);
    }
  }
  const holder = holderOf(node);
  if (under && holder && under.parentNode !== holder) holder.prepend(under);
}

function take(node: Element, { under, words, title, leave }: Shown) {
  leave();
  under?.remove();
  words?.remove();
  shown.delete(node);
  fresh.delete(node);
  node.removeAttribute("data-mark");
  node.removeAttribute("data-mark-edge");
  if (title) node.removeAttribute("title");
  const told = toldOn(node);
  const left = told.getAttribute("aria-describedby")?.split(/\s+/).filter((id) => id !== words?.id).join(" ");
  if (left) told.setAttribute("aria-describedby", left);
  else told.removeAttribute("aria-describedby");
}

/** Where a screen reader hears the sentence: on the element, or on the native control inside
 * one that is drawn around it (`data-around`). */
const toldOn = (node: Element) => (node.hasAttribute("data-around") && node.querySelector("input, select, textarea, a, button")) || node;

/** Where the underlay goes: the element, the first cell of a table row, or nowhere (a bare
 * field is outlined by CSS, a node of a drawing by the drawing). */
function holderOf(node: Element): Element | null {
  if (!(node instanceof HTMLElement) || HOLLOW.test(node.tagName)) return null;
  return node instanceof HTMLTableRowElement ? node.cells[0] ?? null : node;
}

const shapeOf = (node: Element) => (node.getAttribute("data-shape") ?? "box") as Shape;

function underlay(node: Element, kind: MarkKind): HTMLElement | null {
  const holder = holderOf(node);
  if (!holder) return null;
  const under = document.createElement("span");
  under.className = `mark-under mark-${kind} mark-as-${shapeOf(node)}`;
  under.setAttribute("aria-hidden", "true");
  if (fresh.size < MOVING) enter(under, "marks");
  holder.prepend(under);
  return under;
}

const watched = new WeakSet<Element>();
let drawing = 0;

/** Follow the size of an underlay: drawn by the pen while there are few, and inside the screen at its edge. */
function watch(under: HTMLElement, node: Element, { id, marks: [{ kind }] }: Shown): () => void {
  watched.add(under);
  edges ??= watchEdges();
  edges.observe(under);
  if (drawing >= LIMIT) return () => edges!.unobserve(under);
  drawing++;
  // It comes in once: not again when it is drawn anew after scrolling or at another size.
  let coming = under.dataset.enter !== undefined;
  const down = hang({
    on: under, budget: DRAWN,
    paths: (width, height) => strokes(kind, shapeOf(node), width, height, seedOf(id)),
    drawn: (stands) => {
      under.toggleAttribute("data-drawn", stands);
      if (stands && coming) coming = !enter(under, "marks");
    },
  });
  return () => {
    drawing--;
    down();
    edges!.unobserve(under);
  };
}

// --- the edge of the screen ----------------------------------------------------------

let edges: IntersectionObserver | null = null;

/** Tells marks at the right edge of the screen to stay inside, without asking for the layout. */
function watchEdges() {
  const observer = new IntersectionObserver((entries) => {
    for (const { target, boundingClientRect } of entries) {
      const at = target.hasAttribute("data-edge");
      // Once it stays inside it ends 5 px earlier; the badge needs 9 px beside the element.
      const over = boundingClientRect.right + (at ? 5 : 0) + 9 > document.documentElement.clientWidth;
      if (over === at) continue;
      target.toggleAttribute("data-edge", over);
      (target.closest("[data-mark]") ?? target).toggleAttribute("data-mark-edge", over);
    }
  });
  addEventListener("resize", () => {
    for (const { under } of shown.values()) if (under) {
      observer.unobserve(under);
      observer.observe(under);
    }
  });
  return observer;
}
