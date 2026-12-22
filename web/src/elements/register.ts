// The register of one page: every element enters when it appears and leaves when it
// disappears; the index is read from here, never searched in the document. It knows nothing
// of React or of the document, so it runs in Node.
import { entryOf, rowsOf, sameEntry, treeOf, withoutSecret } from "./entries";
import { Marking } from "./marking";
import { Siblings, type Before } from "./siblings";
import type { AnySpec, Branch, IndexEntry, Mark, MarkKind, MarkOwner, Rows, TreeEntry } from "./types";

/** How many rows of a list the index holds at a time. */
export const ROWS = 50;

/** `place` tells where siblings stand: a node in the browser. */
type Item<Place> = { id: string; parent: string | null; spec: AnySpec; place: Place; entry: IndexEntry | null };

export class Register<Place = unknown> {
  /** Counts what entered, left or changed: `page.ready` waits until it stands still. */
  changes = 0;

  private items = new Map<string, Item<Place>>();
  /** Elements whose id another one carries already; they count once that one has left. */
  private twins = new Map<string, Item<Place>[]>();
  private families = new Map<string | null, Siblings<Item<Place>, Place>>();
  private marking = new Marking();
  private rowPlaces = new WeakMap<Rows, Map<string, number>>();
  private flat: IndexEntry[] | null = null;
  private grown: TreeEntry | null = null;

  constructor(private before?: Before<Place>) {}

  get size() {
    return this.items.size;
  }

  /** Ids that more than one element carries right now: a mistake of the page. */
  get twice() {
    return [...this.twins.keys()];
  }

  /** Enter an element. Returns how it leaves again. */
  add(spec: AnySpec, parent: string | null, place: Place): () => void {
    const item: Item<Place> = { id: spec.id, parent: parent === spec.id ? null : parent, spec: withoutSecret(spec), place, entry: null };
    if (this.items.has(item.id)) this.twins.set(item.id, [...(this.twins.get(item.id) ?? []), item]);
    else this.enter(item);
    return () => this.leave(item);
  }

  /** The element says something new about itself. Nothing is rebuilt until someone asks. */
  update(place: Place, spec: AnySpec) {
    const first = this.items.get(spec.id);
    const item = first?.place === place ? first : this.twins.get(spec.id)?.find((twin) => twin.place === place);
    if (!item) return;
    const now = withoutSecret(spec);
    const same = sameEntry(item.spec, now);
    item.spec = now;
    if (!same) this.touch(item.id);
  }

  place(id: string): Place | undefined {
    return this.items.get(id)?.place;
  }

  /** What the element says about itself; for a row that is not drawn, from the data of its list. */
  spec(id: string): AnySpec | undefined {
    return this.items.get(id)?.spec ?? this.row(id)?.spec;
  }

  find(id: string): IndexEntry | undefined {
    const item = this.items.get(id);
    if (item) return this.entry(item);
    const row = this.row(id);
    return row && entryOf(row.spec, row.list, this.marksOn(id));
  }

  // --- marks ---------------------------------------------------------------------

  marksOn(id: string): Mark[] {
    return this.marking.on(id);
  }

  mark(id: string, mark: Mark) {
    this.marking.set(id, mark);
    this.touch(id);
  }

  clear(owner: MarkOwner, id?: string, kind?: MarkKind): string[] {
    const from = this.marking.clear(owner, id, kind);
    for (const key of from) this.touch(key);
    return from;
  }

  // --- the index -----------------------------------------------------------------

  /** Everything on the page, or `under` one element with that element first; parents before
   * children. The array is kept until something changes, so nobody may write into it. */
  index({ under, from = 0 }: Branch = {}): IndexEntry[] {
    if (under === undefined) return (this.flat ??= this.walk());
    const item = this.items.get(under);
    const out: IndexEntry[] = [];
    if (item) this.visit(item, from, out, new Set());
    return out;
  }

  tree({ depth, ...branch }: Branch & { depth?: number } = {}): TreeEntry | null {
    if (branch.under === undefined && depth === undefined) return (this.grown ??= treeOf(this.index()));
    return treeOf(this.index(branch), depth);
  }

  private walk(): IndexEntry[] {
    const out: IndexEntry[] = [];
    const seen = new Set<string>();
    for (const item of this.children(null)) this.visit(item, 0, out, seen);
    // An element whose parent has left (or never entered) still belongs to the page.
    for (const parent of this.families.keys())
      if (parent !== null && !this.items.has(parent)) for (const item of this.children(parent)) this.visit(item, 0, out, seen);
    return out;
  }

  private visit(item: Item<Place>, from: number, out: IndexEntry[], seen: Set<string>) {
    if (seen.has(item.id)) return;
    seen.add(item.id);
    let children = this.children(item.id);
    if (item.spec.kind === "list") {
      const rows = rowsOf(item.spec);
      const drawn = children.filter((child) => child.spec.kind === "row");
      const count = rows?.count ?? drawn.length;
      const to = Math.min(count, from + ROWS);
      out.push(count > to ? { ...this.entry(item), more: count - to } : this.entry(item));
      for (let i = from; i < to; i++) {
        const row = rows ? this.items.get(rows.at(i).id) : drawn[i];
        if (row) this.visit(row, 0, out, seen);
        else out.push(entryOf(withoutSecret(rows!.at(i)), item.id, this.marksOn(rows!.at(i).id)));
      }
      children = from === 0 ? children.filter((child) => child.spec.kind !== "row") : [];
    } else out.push(this.entry(item));
    for (const child of children) this.visit(child, 0, out, seen);
  }

  private entry(item: Item<Place>): IndexEntry {
    return (item.entry ??= entryOf(item.spec, item.parent, this.marksOn(item.id)));
  }

  /** A row a list knows only from its data. Its place is read once per set of rows. */
  private row(id: string): { list: string; spec: AnySpec } | undefined {
    for (const { id: list, spec } of this.items.values()) {
      const rows = rowsOf(spec);
      if (!rows) continue;
      let places = this.rowPlaces.get(rows);
      if (!places) {
        places = new Map(Array.from({ length: rows.count }, (_, i) => [rows.at(i).id, i]));
        this.rowPlaces.set(rows, places);
      }
      const at = places.get(id);
      if (at !== undefined) return { list, spec: withoutSecret(rows.at(at)) };
    }
    return undefined;
  }

  // --- entering and leaving ---------------------------------------------------------

  private children(parent: string | null) {
    return this.families.get(parent)?.inOrder() ?? [];
  }

  private enter(item: Item<Place>) {
    this.items.set(item.id, item);
    let family = this.families.get(item.parent);
    if (!family) this.families.set(item.parent, (family = new Siblings(this.before)));
    family.add(item);
    this.touch(item.id);
  }

  private leave(item: Item<Place>) {
    const twins = this.twins.get(item.id)?.filter((twin) => twin !== item) ?? [];
    if (this.items.get(item.id) === item) {
      this.items.delete(item.id);
      const family = this.families.get(item.parent)!;
      family.remove(item);
      if (family.empty) this.families.delete(item.parent);
      const next = twins.shift();
      if (next) this.enter(next);
      else this.touch(item.id);
    }
    if (twins.length) this.twins.set(item.id, twins);
    else this.twins.delete(item.id);
  }

  private touch(id: string) {
    const item = this.items.get(id);
    if (item) item.entry = null;
    this.changes++;
    this.flat = null;
    this.grown = null;
  }
}
