// How each of the six marks is drawn: its outline in the shape of the element, its filling, a
// second stroke for a problem. The dashes, the widths and the colours are in marks.css.
import type { MarkKind, Shape } from "../elements/types";
import { draw, markup, type Fill } from "./pen";

const FILLS: Partial<Record<MarkKind, Fill>> = { important: "solid", problem: "hachure", done: "solid" };

/** The outline of a mark. A whole stroke is cut into its pieces, so that the pen can draw one after the other. */
export function strokes(kind: MarkKind, shape: Shape, width: number, height: number, seed: number): string {
  const outline = shape === "row" ? "box" : shape;
  const broken = kind === "missing" || kind === "new";
  const paths = [...draw(outline, width, height, { fill: FILLS[kind], seed, gap: 7, single: broken })];
  const all = broken ? markup(paths) : markup(paths.filter((p) => p.part !== "stroke")) + pieces(paths.filter((p) => p.part === "stroke").map((p) => p.d));
  if (kind !== "problem") return all;
  // double: the same shape once more, just inside
  const inner = draw(outline, width - 7, height - 7, { seed: seed + 1 }).map((p) => p.d);
  return `${all}<g transform="translate(3.5 3.5)">${pieces(inner)}</g>`;
}

function pieces(strokes: string[]) {
  const parts = strokes.flatMap((d) => d.split(/(?=M)/)).filter((d) => d.trim());
  return parts.map((d, i) => `<path class="pen-line" pathLength="1" style="--i:${i};--n:${parts.length}" d="${d}"/>`).join("");
}
