// The nodes of the drawn map as elements of the page, and the marks on them. The drawing is
// not React's: excaliplant makes it, so each node is entered by hand, and a mark is a copy of
// the node's own outline put behind it (docs/design-element-system.md, section 4).
import { useLayoutEffect } from "react";
import { useElement, type ControlSpec, type ElementSpec, type MarkKind } from "../elements";
import { go } from "../lib";

export type Hook = { id: string; kind: string; name: string };
/** A node of the map: its hook, and the parts of the drawing that make it. */
export type Node = { key: string; hook: Hook; parts: SVGGElement[] };

/** Where the details of a node are, if it has any. */
export const detailsOf = ({ id, kind }: Hook) =>
  kind === "guest" ? `/guests/${encodeURIComponent(id)}`
  : kind === "host" ? `/hosts/${encodeURIComponent(id)}`
  : ["switch", "gateway", "ap"].includes(kind) ? `/devices/${encodeURIComponent(id)}` : null;

export const MapNodes = ({ id, nodes }: { id: string; nodes: readonly Node[] }) =>
  <>{nodes.map((node) => <MapNode key={node.key} id={`${id}/${node.key}`} node={node} />)}</>;

function MapNode({ id, node: { hook, parts } }: { id: string; node: Node }) {
  const [first] = parts;
  const path = detailsOf(hook);
  const select = async () => {
    // A second press would take the selection back.
    if (first.getAttribute("aria-pressed") !== "true") first.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    return { ok: true } as const;
  };
  const open = async () => {
    if (path) go(path);
    return { ok: true } as const;
  };
  // A part that shows something and can be chosen or opened.
  const spec: ElementSpec & Pick<ControlSpec, "actions"> = {
    id, name: hook.name, kind: "node", value: hook.kind, share: "value",
    actions: [{ name: "select", effect: "look", run: select }, ...(path ? [{ name: "open", effect: "look" as const, run: open }] : [])],
  };
  const el = useElement(spec);
  useLayoutEffect(() => {
    if (!el.ref) return undefined;
    first.setAttribute("data-el", id);
    first.setAttribute("data-kind", "node");
    first.setAttribute("data-shape", "box");
    const leave = el.ref(first);
    const watch = new MutationObserver(() => drawMark(first, parts));
    watch.observe(first, { attributes: true, attributeFilter: ["data-mark"] });
    drawMark(first, parts);
    return () => {
      watch.disconnect();
      clearMark(first);
      leave?.();
    };
  }, [el.ref, first]);
  return null;
}

const SVG = "http://www.w3.org/2000/svg";
const BADGES: Record<MarkKind, string> = { important: "→", edited: "•", missing: "?", problem: "!", new: "+", done: "✓" };
const clearMark = (node: SVGGElement) => node.querySelectorAll(":scope > .map-mark, :scope > .map-badge").forEach((n) => n.remove());

/** The outline of a node once more, without its words. */
function outline(parts: SVGGElement[]) {
  const copy = document.createElementNS(SVG, "g");
  for (const part of parts) {
    const base = part.querySelector('[data-excaliplant-variant="base"]')?.cloneNode(true) as SVGGElement | undefined;
    if (!base) continue;
    base.removeAttribute("data-excaliplant-variant");
    base.querySelectorAll("text").forEach((text) => text.remove());
    copy.append(base);
  }
  return copy;
}

function drawMark(node: SVGGElement, parts: SVGGElement[]) {
  clearMark(node);
  const kind = node.getAttribute("data-mark") as MarkKind | null;
  if (!kind) return;
  const under = document.createElementNS(SVG, "g");
  under.setAttribute("class", "map-mark");
  under.setAttribute("data-kind", kind);
  under.setAttribute("aria-hidden", "true");
  under.append(outline(parts));
  if (kind === "problem") {
    // Double: a gap in the colour of the paper, and a thin line in it again.
    const gap = outline(parts);
    gap.setAttribute("class", "map-gap");
    under.append(gap, outline(parts));
  }
  node.prepend(under);
  const box = node.getBBox();
  const badge = document.createElementNS(SVG, "g");
  badge.setAttribute("class", "map-badge");
  badge.setAttribute("aria-hidden", "true");
  badge.setAttribute("transform", `translate(${box.x + box.width}, ${box.y})`);
  badge.innerHTML = '<circle r="12"></circle><text text-anchor="middle" dominant-baseline="central"></text>';
  badge.querySelector("text")!.textContent = BADGES[kind];
  node.append(badge);
}
