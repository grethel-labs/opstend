// Types what an element already holds, also with bold words, lists and links in it. The text
// itself is never touched: what is not typed yet is painted transparent with the highlights
// of CSS, so nothing moves, nothing stands twice, and a reader has all of it from the start.
import { reduced, typingTime } from "./motion";

const NAME = "look-untyped";
/** Things that show more than their letters (a dot, a frame): not seen until they are reached. */
const FRAMED = "li, code, pre, a, hr, svg";
/** A click or a key shows the rest; so does a page nobody sees. */
const SKIP = ["pointerdown", "keydown", "visibilitychange"] as const;

/** Type the content of `root`. Returns what stops it and shows everything. Without support
 * in the browser, and with less movement asked for, everything is there at once. */
export function type(root: HTMLElement): () => void {
  if (reduced() || document.hidden || typeof Highlight === "undefined" || !CSS.highlights) return () => undefined;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const pieces: { node: Text; from: number }[] = [];
  let letters = 0;
  while (walk.nextNode()) {
    const node = walk.currentNode as Text;
    pieces.push({ node, from: letters });
    letters += node.length;
  }
  if (!letters) return () => undefined;
  const framed = [...root.querySelectorAll<HTMLElement>(FRAMED)].map((node) => ({
    node, from: pieces.find((piece) => node.contains(piece.node) || node.compareDocumentPosition(piece.node) & Node.DOCUMENT_POSITION_FOLLOWING)?.from ?? letters,
  }));
  const rest = document.createRange();
  let hidden = CSS.highlights.get(NAME);
  if (!hidden) CSS.highlights.set(NAME, (hidden = new Highlight()));
  const show = (count: number) => {
    const piece = pieces.findLast((p) => p.from <= count)!;
    rest.setStart(piece.node, Math.min(piece.node.length, count - piece.from));
    rest.setEnd(root, root.childNodes.length);
    for (const { node, from } of framed) node.toggleAttribute("data-untyped", from >= count);
  };
  let frame = 0;
  const all = () => {
    cancelAnimationFrame(frame);
    for (const what of SKIP) document.removeEventListener(what, all, true);
    hidden.delete(rest);
    for (const { node } of framed) node.removeAttribute("data-untyped");
    delete root.dataset.typing;
  };
  show(0);
  hidden.add(rest);
  root.dataset.typing = "";
  const start = performance.now();
  const time = typingTime(letters);
  const step = () => {
    const part = (performance.now() - start) / time;
    if (part >= 1) return all();
    show(Math.floor(part * letters));
    frame = requestAnimationFrame(step);
    return undefined;
  };
  frame = requestAnimationFrame(step);
  for (const what of SKIP) document.addEventListener(what, all, true);
  return all;
}
