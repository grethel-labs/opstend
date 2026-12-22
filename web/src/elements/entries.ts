// From what an element says about itself to what the index says about it.
import type { ActionSpec, AnySpec, IndexEntry, Mark, Rows, TreeEntry } from "./types";

export const actionsOf = (spec: AnySpec): ActionSpec[] => ("actions" in spec ? spec.actions : []);
export const rowsOf = (spec: AnySpec): Rows | undefined => ("rows" in spec ? spec.rows : undefined);

/** Secrets never enter the register, whatever the author wrote. */
export function withoutSecret(spec: AnySpec): AnySpec {
  const secret = spec.kind === "secret" || spec.kind === "password";
  return secret && spec.value !== undefined ? { ...spec, value: undefined } : spec;
}

/** Whether two versions of an element read the same in the index. */
export function sameEntry(a: AnySpec, b: AnySpec) {
  if (a.kind !== b.kind || a.name !== b.name || a.state !== b.state || a.value !== b.value || rowsOf(a) !== rowsOf(b)) return false;
  const [x, y] = [actionsOf(a), actionsOf(b)];
  return x.length === y.length && x.every((action, i) => action.name === y[i].name && action.effect === y[i].effect);
}

export function entryOf(spec: AnySpec, parent: string | null, marks: Mark[]): IndexEntry {
  const entry: IndexEntry = {
    id: spec.id, parent, kind: spec.kind, name: spec.name,
    marks: [...new Set(marks.map((m) => m.kind))],
    actions: actionsOf(spec).map(({ name, effect }) => ({ name, effect })),
  };
  if (spec.state !== undefined) entry.state = spec.state;
  if (spec.value !== undefined) entry.value = spec.value;
  return entry;
}

/** The flat index as a tree: one pass. `depth` 1 is the first entry with its children. */
export function treeOf(flat: IndexEntry[], depth = Infinity): TreeEntry | null {
  const known = new Map<string, { entry: TreeEntry; level: number }>();
  for (const entry of flat) {
    const above = known.get(entry.parent ?? "") ?? known.get(flat[0].id);
    const grown = { entry: { ...entry, children: [] }, level: above ? above.level + 1 : 0 };
    known.set(entry.id, grown);
    if (above && grown.level <= depth) above.entry.children.push(grown.entry);
  }
  return flat.length ? known.get(flat[0].id)!.entry : null;
}
