// The shapes the pen knows, by name: how each is laid into a box of `w` by `h` pixels.
import type { RoughGenerator } from "roughjs/bin/generator";
import type { Drawable, Options } from "roughjs/bin/core";

type Lay = (g: RoughGenerator, w: number, h: number, o: Options) => Drawable[];

/** A rectangle with round corners as a path; half the height as radius makes a pill. */
export function rounded(x: number, y: number, w: number, h: number, radius: number): string {
  const r = Math.max(0, Math.min(radius, w / 2, h / 2));
  const corner = (dx: number, dy: number) => `a${r} ${r} 0 0 1 ${dx} ${dy}`;
  return `M${x + r} ${y}h${w - 2 * r}${corner(r, r)}v${h - 2 * r}${corner(-r, r)}h${-(w - 2 * r)}${corner(-r, -r)}v${-(h - 2 * r)}${corner(r, -r)}Z`;
}

/** The second stroke of a shape without its filling. */
const line = (o: Options): Options => ({ ...o, fill: undefined });

export const SHAPES = {
  box: (g, w, h, o) => [g.rectangle(2, 2, w - 4, h - 4, o)],
  pill: (g, w, h, o) => [g.path(rounded(2, 2, w - 4, h - 4, h), o)],
  circle: (g, w, h, o) => [g.ellipse(w / 2, h / 2, w - 3, h - 3, o)],
  /** The second stroke inside a circle. */
  "inner-circle": (g, w, h, o) => [g.ellipse(w / 2, h / 2, w - 12, h - 12, o)],
  /** The divider under a row. */
  row: (g, w, h, o) => [g.line(4, h - 1, w - 4, h - 1, o)],
  /** The edge above a bar at the bottom. */
  top: (g, w, _h, o) => [g.line(4, 1, w - 4, 1, o)],
  /** The edge beside the navigation. */
  side: (g, w, h, o) => [g.line(w - 1, 0, w - 1, h, o)],
  /** The stroke under the chosen tab: there and back. */
  underline: (g, w, h, o) => [g.line(1, h - 3, w - 1, h - 3, { ...o, roughness: 1.6 }), g.line(w - 2, h - 1, 4, h, o)],
  /** The marker behind the chosen entry: only its filling. */
  marker: (g, w, h, o) => [g.rectangle(3, h * 0.14, w - 6, h * 0.72, { ...o, stroke: "none" })],
  right: (g, w, h, o) => [g.line(2, h / 2, w - 4, h / 2, line(o)), g.linearPath([[w - 13, h / 2 - 7], [w - 3, h / 2], [w - 13, h / 2 + 7]], line(o))],
  down: (g, w, h, o) => [g.line(w / 2, 2, w / 2, h - 4, line(o)), g.linearPath([[w / 2 - 7, h - 13], [w / 2, h - 3], [w / 2 + 7, h - 13]], line(o))],
  /** What Zorec says, with its tail to the left. */
  bubble: (g, w, h, o) => [g.polygon([[2, 2], [w - 2, 3], [w - 3, h - 2], [2, h - 3], [3, Math.min(46, h - 4)], [-15, Math.min(34, h / 2)], [2, Math.min(24, h / 3)]], o)],
} satisfies Record<string, Lay>;

export type ShapeName = keyof typeof SHAPES;
