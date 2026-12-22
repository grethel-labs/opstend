// The one hook every visible part goes through: it enters what the part says about itself
// into the register of the page and gives back the props for its DOM node.
import { useCallback, useLayoutEffect, useRef } from "react";
import { usePlace } from "./Page";
import type { AnySpec, ElementKind, Shape } from "./types";

const SHAPES: Partial<Record<ElementKind, Shape>> = { row: "row", switch: "pill" };

export interface ElementProps {
  ref: (node: Element | null) => (() => void) | undefined;
  "data-el": string;
  "data-kind": ElementKind;
  "data-shape": Shape;
}

/** `shape` is the outline the part is drawn with; its mark takes the same one. */
export function useElement(spec: AnySpec, { shape }: { shape?: Shape } = {}): ElementProps {
  const { page, parent } = usePlace();
  // The node and what the page was told about it last.
  const at = useRef<{ node: Element; said: AnySpec } | null>(null);
  const ref = useCallback((node: Element | null) => {
    if (!node) return undefined;
    at.current = { node, said: spec };
    const leave = page.enter(spec, parent, node);
    return () => {
      at.current = null;
      leave();
    };
  }, [page, parent, spec.id]);
  // After every render: what is new about it, and its marks if React wrote over them.
  useLayoutEffect(() => {
    const now = at.current;
    if (!now || now.said === spec) return;
    now.said = spec;
    page.update(spec, now.node);
  });
  return { ref, "data-el": spec.id, "data-kind": spec.kind, "data-shape": shape ?? SHAPES[spec.kind] ?? "box" };
}
