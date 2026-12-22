// Draws the outline of its parent by hand. Only base components and drawings use it; pages
// say what a thing is and never call the pen.
import { useLayoutEffect, useRef } from "react";
import { hang, type Budget } from "./easel";
import { draw, seedOf, type Fill } from "./pen";
import type { ShapeName } from "./shapes";

/** More outlines than this at once and the rest keep their CSS border. */
const OUTLINES: Budget = { limit: 400, used: 0 };

/** Put it first into the element whose outline it is. The hand comes from the id of that
 * element (`data-el`) unless `seed` names one. */
export function Sketch({ shape, fill, seed }: { shape: ShapeName; fill?: Fill; seed?: number }) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const on = ref.current!;
    const host = on.parentElement!;
    host.dataset.sketch = shape;
    const leave = hang({
      on, budget: OUTLINES,
      paths: (width, height) => draw(shape, width, height, { fill, seed: seed ?? seedOf(host.dataset.el ?? shape) }),
      drawn: (stands) => host.toggleAttribute("data-drawn", stands),
    });
    return () => {
      leave();
      delete host.dataset.sketch;
    };
  }, [shape, fill, seed]);
  return <span ref={ref} className={fill ? `sketch sketch-${fill}` : "sketch"} aria-hidden="true" />;
}
