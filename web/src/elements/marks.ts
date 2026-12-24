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

/** The sign in the badge of a node in a drawing; elsewhere marks.css writes it. */
const BADGES: Record<MarkKind, string> = { important: "→", edited: "•", missing: "?", problem: "!", new: "+", done: "✓" };
const SVG = "http://www.w3.org/2000/svg";

type Shown = { id: string; marks: Mark[]; text: string; under: Element | null; badge: SVGElement | null; words: HTMLElement | null; title: boolean; leave: () => void };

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
    before?.badge?.remove();
    const under = drawnBySvg(node) ? copied(node, kind) : underlay(node, kind);
    shown.set(node, { id, marks, text, words: before?.words ?? null, title: before?.title ?? false, under, badge: null, leave: () => undefined });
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
    if (mine.under instanceof HTMLElement && !watched.has(mine.under)) mine.leave = watch(mine.under, node, mine);
    if (drawnBySvg(node)) mine.badge ??= badge(node, mine.marks[0].kind);
    keep(node);
  }
}

/** Put back what a render of React has taken away: it writes the text and the attributes of its own nodes. */
export function keep(node: Element) {
  const mine = shown.get(node);
  if (!mine) return;
  const { words, under, badge } = mine;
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
  if (under && drawnBySvg(node) && !under.isConnected) behind(node, under);
  if (badge && !badge.isConnected) above(node, badge);
}

function take(node: Element, { under, badge, words, title, leave }: Shown) {
  leave();
  under?.remove();
  badge?.remove();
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

// --- a node in a drawing ---------------------------------------------------------------

/** An element inside an SVG. */
const drawnBySvg = (node: Element): node is SVGGraphicsElement => node instanceof SVGElement && node.ownerSVGElement !== null;
/** The class of a part of a mark. A drawing may name itself in `data-drawing`; its own name for
 * the part is then added (`map-mark`), so that its style sheet reaches it. */
const classes = (node: Element, part: "mark" | "gap" | "badge", own: string) =>
  node.hasAttribute("data-drawing") ? `${own} ${node.getAttribute("data-drawing")}-${part}` : own;
/** Whether the node can hold its copy and badge; a single shape has them beside it. */
const holds = (node: Element) => /^(g|a|switch)$/.test(node.localName);
const behind = (node: Element, part: Element) => (holds(node) ? node.prepend(part) : node.before(part));
const above = (node: Element, part: Element) => (holds(node) ? node.append(part) : node.after(part));
const OWN = "[data-mark-part]";

/** The outline of a node once more, without its words. A node made of several parts of the
 * drawing names them with a selector in `data-outline`. */
function outline(node: Element): SVGGElement {
  const named = node.getAttribute("data-outline");
  const parts = named ? [...(node as SVGElement).ownerSVGElement!.querySelectorAll(named)]
    : holds(node) ? [...node.children].filter((child) => !child.matches(OWN)) : [node];
  const copy = document.createElementNS(SVG, "g");
  for (const part of parts) {
    const clone = part.cloneNode(true) as Element;
    clone.querySelectorAll(`text, title, desc, ${OWN}`).forEach((n) => n.remove());
    if (clone.matches("text, title, desc")) continue;
    // Nothing that names the original: it would be found, styled or counted twice.
    for (const each of [clone, ...clone.querySelectorAll("*")])
      for (const name of each.getAttributeNames()) if (name === "id" || name.startsWith("data-") || name.startsWith("aria-")) each.removeAttribute(name);
    copy.append(clone);
  }
  return copy;
}

function copied(node: SVGGraphicsElement, kind: MarkKind): SVGGElement {
  const under = document.createElementNS(SVG, "g");
  under.setAttribute("class", classes(node, "mark", `mark-svg mark-${kind}`));
  under.setAttribute("data-kind", kind);
  under.setAttribute("data-mark-part", "");
  under.setAttribute("aria-hidden", "true");
  under.append(outline(node));
  if (kind === "problem") {
    // Double: a gap in the colour of the paper, and a thin line in it again.
    const gap = outline(node);
    gap.setAttribute("class", classes(node, "gap", "mark-gap"));
    under.append(gap, outline(node));
  }
  behind(node, under);
  return under;
}

function badge(node: SVGGraphicsElement, kind: MarkKind): SVGElement {
  const box = node.getBBox();
  const badge = document.createElementNS(SVG, "g");
  badge.setAttribute("class", classes(node, "badge", `mark-badge mark-${kind}`));
  badge.setAttribute("data-mark-part", "");
  badge.setAttribute("aria-hidden", "true");
  const own = holds(node) ? "" : `${node.getAttribute("transform") ?? ""} `;
  badge.setAttribute("transform", `${own}translate(${box.x + box.width}, ${box.y})`);
  badge.innerHTML = '<circle r="12"></circle><text text-anchor="middle" dominant-baseline="central"></text>';
  badge.querySelector("text")!.textContent = BADGES[kind];
  above(node, badge);
  return badge;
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
