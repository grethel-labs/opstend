// The nodes of the drawn map as elements of the page. The drawing is not React's: excaliplant
// makes it, so each node is entered by hand. Marks draw themselves there (elements/marks.ts);
// a node only says which parts of the drawing are its outline.
import { useLayoutEffect } from "react";
import { useElement, type ControlSpec, type ElementSpec } from "../elements";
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

function MapNode({ id, node: { key, hook, parts } }: { id: string; node: Node }) {
  const [first] = parts;
  // Every part of the node has an outline of its own, in the drawing's base variant.
  const outline = `[data-excaliplant-hook-id="${CSS.escape(key)}"] [data-excaliplant-variant="base"]`;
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
    first.setAttribute("data-outline", outline);
    // The map's own class names on the copy and the badge: components/topology.css styles them.
    first.setAttribute("data-drawing", "map");
    return el.ref(first) ?? undefined;
  }, [el.ref, first, outline]);
  return null;
}
