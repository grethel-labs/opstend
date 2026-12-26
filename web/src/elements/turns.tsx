// A page appears from the top down (#943): while something on it still waits for its first
// data, what stands after it is there already (and asks for its own data) but is not drawn,
// so nothing that a person can press moves away. Nobody reaches what is not drawn: it is out
// of the keyboard's way, not read out, and not in the index of the page.
//
// What waits says so in the document: `<Loading />` does, and a part that draws nothing (or
// less) until its data is there puts `<Waits on={…} />` in its place, which says "Loading …"
// there. What was drawn once
// stays, and after ten seconds nothing is held back any more.
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { Loading } from "../components/Loading";
import { usePage } from "./Page";
import { LATER } from "./view";
import { askAgain } from "../look/easel";

/** How long a page holds back what stands below, for all its parts together. */
export const TURNS_MS = 10_000;
const WAITS = "data-waits-load";

/** Stands where something comes later: what follows is drawn once it is there. */
export function Waits({ on }: { on: boolean }) {
  return on ? <Loading /> : null;
}

/** Whether a person could see it: not in a closed group, and its box takes room. By hand:
 * `checkVisibility` is missing in Safari before 17.4. */
const seen = (node: Element) => !node.closest("details:not([open]) > :not(summary)") && node.parentElement!.getClientRects().length > 0;

/** Hold back one part, and say whether it was. An empty place where news is read out later
 * (`data-announces`) is never held: a screen reader only says what comes into a place it
 * already knows. It takes no room, so what surrounds it is held part by part. */
function hold(node: Element, drawn: WeakSet<Element>): boolean {
  if (drawn.has(node) || node.matches("dialog, [data-announces]") || node.contains(document.activeElement)) return false;
  if (node.querySelector("[data-announces]")) return [...node.children].map((child) => hold(child, drawn)).includes(true);
  node.setAttribute(LATER, "");
  return true;
}

/** Hide what has never been drawn and stands after the first thing that waits. */
function arrange(root: HTMLElement, drawn: WeakSet<Element>, open: boolean, added: Element[] | null): boolean {
  const before = root.querySelectorAll(`[${LATER}]`);
  for (const node of before) node.removeAttribute(LATER);
  let holding = false;
  // What waits in a dialog or in a closed group holds nothing back.
  const first = open ? undefined : [...root.querySelectorAll(`[${WAITS}]`)]
    .find((node) => !node.closest("dialog") && seen(node));
  // Nothing waits and nothing was held back: only what is new has to be remembered. A page
  // changes often (words that are typed, live values), and must not be read through each time.
  if (!first && !before.length && added) {
    for (const node of added) {
      drawn.add(node);
      for (const inner of node.querySelectorAll("*")) drawn.add(inner);
    }
    return false;
  }
  // A row whose things move each other waits as a whole (`data-together`).
  const together = first?.parentElement!.closest("[data-together]");
  if (together && !drawn.has(together)) {
    together.setAttribute(LATER, "");
    holding = true;
  }
  for (let node: Element | undefined = together && !drawn.has(together) ? together : first; node && node !== root; node = node.parentElement!) {
    for (let next = node.nextElementSibling; next; next = next.nextElementSibling) holding = hold(next, drawn) || holding;
  }
  // What is drawn now for the first time: the pen is asked about it again.
  for (const node of before) if (!node.hasAttribute(LATER)) askAgain(node);
  for (const node of root.querySelectorAll("*")) if (!node.closest(`[${LATER}]`)) drawn.add(node);
  return holding;
}

/** For the one box the pages stand in. `page` names the page shown, `address` changes with
 * its tabs too: each starts the ten seconds anew, another page forgets what was drawn. */
export function useTurns(box: RefObject<HTMLElement | null>, page: string, address: string) {
  const view = usePage();
  const drawn = useRef({ page, nodes: new WeakSet<Element>() });
  const [holding, setHolding] = useState(false);

  useLayoutEffect(() => {
    const root = box.current!;
    if (drawn.current.page !== page) drawn.current = { page, nodes: new WeakSet() };
    let open = false;
    const run = (records?: MutationRecord[]) => setHolding(arrange(root, drawn.current.nodes, open,
      records ? records.flatMap((r) => [...r.addedNodes].filter((n) => n instanceof Element)) : null));
    // Told before the browser draws what React has just put there.
    const watch = new MutationObserver((records) => run(records));
    watch.observe(root, { childList: true, subtree: true });
    run();
    const patience = setTimeout(() => { open = true; run(); }, TURNS_MS);
    return () => {
      watch.disconnect();
      clearTimeout(patience);
    };
  }, [box, page, address]);

  // Neither a person nor Zorec is told the page is ready while a part of it is still to come.
  useEffect(() => (holding ? view.hold() : undefined), [view, holding]);
}
