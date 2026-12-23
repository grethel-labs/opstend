// The one pen of the web app: rough.js behind one function. It gives paths without colours;
// CSS decides those (`--rs` stroke, `--rf` filling, `--rw` width). The same shape, size,
// filling and seed always give the same strokes, on every device.
import rough from "roughjs";
import type { Drawable, Options } from "roughjs/bin/core";
import { SHAPES, type ShapeName } from "./shapes";

/** solid: filled things. hachure: look here. zigzag: the chosen one. The others tell the moods
 * of Zorec apart (zorec/moods.ts). */
export type Fill = "solid" | "hachure" | "zigzag" | "cross-hatch" | "dots" | "dashed" | "waves";

export interface Pen {
  fill?: Fill;
  /** Which hand it is drawn with; `seedOf(id)` for an element. */
  seed?: number;
  /** Pixels between the strokes of a filling. */
  gap?: number;
  /** How the strokes of a filling lie, in degrees. */
  angle?: number;
  /** One stroke instead of two, for lines that are dashed or dotted. */
  single?: boolean;
}

export interface Path {
  part: "stroke" | "wash" | "hatch";
  d: string;
}

const generator = rough.generator();
const PARTS = { path: "stroke", fillPath: "wash", fillSketch: "hatch" } as const;
/** How many different drawings are kept: rows of a list share theirs. */
const KEPT = 1000;
/** How many hands there are: enough that neighbours differ, few enough that a long list
 * whose rows have one size needs only a handful of drawings. */
const HANDS = 12;
/** A line longer than this bows no further: rough.js bows it by its length, and the side of
 * a card as tall as ten screens would end beyond the screen. */
const STRAIGHT = 600;
/** The way a hatching usually leans. */
const SLANT = -41;
const drawings = new Map<string, readonly Path[]>();

/** The hand of an element: always the same for the same id. */
export function seedOf(id: string): number {
  let hash = 2166136261;
  for (let i = 0; i < id.length; i++) hash = Math.imul(hash ^ id.charCodeAt(i), 16777619);
  return ((hash >>> 0) % HANDS) + 1;
}

/** Draw a shape into a box of `width` by `height` pixels. */
export function draw(shape: ShapeName, width: number, height: number, { fill, seed = 1, gap = 5, angle = SLANT, single = false }: Pen = {}): readonly Path[] {
  const [w, h] = [Math.round(width), Math.round(height)];
  const key = `${shape} ${w} ${h} ${fill ?? ""} ${seed} ${gap} ${angle} ${single}`;
  let paths = drawings.get(key);
  if (paths) return paths;
  const options: Options = { seed, roughness: Math.max(w, h) < 40 ? 0.5 : w > 260 ? 1.15 : 0.85, bowing: Math.min(1, STRAIGHT / Math.max(w, h)), strokeWidth: 1.6, disableMultiStroke: single };
  if (fill) Object.assign(options, filling(fill, fill === "zigzag" ? 6 : gap, angle));
  paths = steady(seed, () => SHAPES[shape](generator, w, h, options).flatMap(pathsOf));
  if (drawings.size >= KEPT) drawings.delete(drawings.keys().next().value!);
  drawings.set(key, paths);
  return paths;
}

/** Draw along an SVG path instead of a named shape: the parts of Zorec's figure. Not kept. */
export function trace(way: string, { fill, seed = 1, gap = 5, angle = SLANT, rough: roughness = 0.6 }: Pen & { rough?: number } = {}): readonly Path[] {
  return steady(seed, () => pathsOf(generator.path(way, { seed, roughness, strokeWidth: 2, ...(fill && filling(fill, gap, angle)) })));
}

const pathsOf = (drawing: Drawable): Path[] => drawing.sets
  .filter((set) => set.type !== "path" || drawing.options.stroke !== "none")
  .map((set) => ({ part: PARTS[set.type], d: generator.opsToPath(set, 1) }));

function filling(fill: Fill, gap: number, angle: number): Options {
  return {
    fill: "#000", fillStyle: fill === "waves" ? "zigzag-line" : fill, fillWeight: fill === "zigzag" ? 3.2 : fill === "dots" ? 1.6 : 1,
    hachureGap: gap, hachureAngle: angle, dashOffset: 6, dashGap: 5, zigzagOffset: 3,
  };
}

/** rough.js asks Math.random for some fillings even when it has a seed. While the pen draws,
 * that answers from the seed too. */
function steady<T>(seed: number, work: () => T): T {
  const real = Math.random;
  let state = seed | 0;
  Math.random = () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  try {
    return work();
  } finally {
    Math.random = real;
  }
}

/** The paths as SVG text. It holds only numbers and names from here, nothing from outside. */
export const markup = (paths: readonly Path[]) => paths.map(({ part, d }) => `<path class="pen-${part}" d="${d}"/>`).join("");
