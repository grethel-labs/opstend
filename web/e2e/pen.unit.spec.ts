import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { draw, markup, seedOf } from "../src/look/pen";
import { SHAPES, type ShapeName } from "../src/look/shapes";

const css = (name: string) => readFileSync(new URL(`../src/look/${name}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const numbers = (d: string) => d.match(/-?\d+(\.\d+)?/g)!.map(Number);

test("the same element gets the same strokes, also after everything else was drawn", () => {
  const all = () => (Object.keys(SHAPES) as ShapeName[]).flatMap((shape) =>
    ([undefined, "solid", "hachure", "zigzag"] as const).map((fill) => markup(draw(shape, 180, 44, { fill, seed: 3 }))));
  const first = all();
  // More different drawings than are kept, so nothing of the first is left.
  for (let w = 0; w < 1100; w++) draw("box", 50 + w, 30, { seed: 5 });
  expect(all()).toEqual(first);
  // Only the marker without a filling draws nothing: it is a filling and no outline.
  expect(first.filter((svg) => !svg.includes("<path"))).toHaveLength(1);
});

test("the pen leaves Math.random as it was", () => {
  const before = Math.random;
  draw("box", 321, 123, { fill: "zigzag", seed: 9 });
  expect(Math.random).toBe(before);
});

test("rows of one size share a handful of drawings; an id always has the same hand", () => {
  const drawings = new Set(Array.from({ length: 500 }, (_, i) => draw("row", 900, 52, { seed: seedOf(`jobs/${i}`) })));
  expect(drawings.size).toBeGreaterThan(5);
  expect(drawings.size).toBeLessThanOrEqual(12);
  expect(seedOf("config/username")).toBe(seedOf("config/username"));
  expect(draw("box", 100.4, 40.2, { seed: 2 }), "sizes are rounded to whole pixels").toBe(draw("box", 100, 40, { seed: 2 }));
});

const reach = (shape: ShapeName, w: number, h: number, seed: number) => {
  for (const { d } of draw(shape, w, h, { seed })) {
    const all = numbers(d);
    const [xs, ys] = [all.filter((_, i) => i % 2 === 0), all.filter((_, i) => i % 2 === 1)];
    expect(Math.min(...xs), shape).toBeGreaterThan(-6);
    expect(Math.max(...xs), shape).toBeLessThan(w + 6);
    expect(Math.min(...ys), shape).toBeGreaterThan(-6);
    expect(Math.max(...ys), shape).toBeLessThan(h + 6);
  }
};

test("a shape stays at the size of its element", () => {
  for (const shape of ["box", "pill", "circle"] as const)
    for (const [w, h] of [[60, 44], [180, 44], [900, 400]]) reach(shape, w, h, 4);
});

test("the sides of a very tall card and the line under a very wide row do not bow out of it", () => {
  for (let seed = 1; seed <= 12; seed++) {
    reach("box", 340, 12_000, seed);
    reach("row", 6000, 52, seed);
  }
});

test("the pen writes no colours", () => {
  expect(markup(draw("box", 90, 40, { fill: "hachure" }))).not.toMatch(/#|rgb|(stroke|fill)=/);
});

test("only transform, opacity and the stroke offset are animated, with the shared times and curves", () => {
  const motion = css("motion.css");
  const frames = [...motion.matchAll(/@keyframes ([\w-]+) \{((?:[^{}]*\{[^{}]*\})+)\s*\}/g)];
  expect(frames.length).toBe((motion.match(/@keyframes/g) ?? []).length);
  expect(frames.length).toBeGreaterThan(8);
  for (const [, name, body] of frames)
    for (const [, property] of body.matchAll(/([\w-]+)\s*:/g))
      expect(["opacity", "translate", "scale", "rotate", "stroke-dashoffset"], name).toContain(property);
  for (const [, value] of motion.matchAll(/(?:animation|transition):([^;]+);/g))
    expect(value.trim(), "a time and a curve from the tokens").toMatch(/^none !important$|^[\w-]+ (var\(--t-|calc\(var\(--t-).*(var\(--e-|linear)/);
  for (const [, property] of motion.matchAll(/transition: ([\w-]+)/g)) expect(["none", "scale", "translate", "opacity"]).toContain(property);
});

test("the style sheets of the look change no name that styles.css uses", () => {
  const old = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");
  const names = (text: string) => new Set([...text.matchAll(/(?:^|[{;\s])(--[\w-]+)\s*:/g)].map((m) => m[1]));
  const screen = css("tokens.css").split("@media print")[0] + css("motion.css") + css("marks.css");
  const taken = names(old);
  expect(taken.size).toBeGreaterThan(20);
  expect([...names(screen)].filter((name) => taken.has(name))).toEqual([]);
  const classes = (text: string) => new Set([...text.matchAll(/\.([a-z][\w-]*)/g)].map((m) => m[1]));
  const ours = classes(screen.replace(/url\([^)]*\)|\d\.\d/g, ""));
  expect([...ours].filter((name) => classes(old).has(name))).toEqual([]);
});

test("light and dark name the same colours; both ways to dark agree", () => {
  const tokens = css("tokens.css");
  const block = (start: string) => {
    const from = tokens.indexOf(start);
    expect(from, start).toBeGreaterThanOrEqual(0);
    return Object.fromEntries([...tokens.slice(from, tokens.indexOf("}", from)).matchAll(/(--look-[\w-]+): (#\w+)/g)].map((m) => [m[1], m[2]]));
  };
  const [light, system, chosen] = [block(":root {"), block(":root:not("), block(':root[data-theme="dark"]')];
  expect(system).toEqual(chosen);
  expect(Object.keys(light).sort()).toEqual(Object.keys(chosen).sort());
});
