// Which marks are on which element. They stay when an element goes and comes back (another
// tab, a row scrolled out); the page clears them when a person leaves it.
import type { Mark, MarkKind, MarkOwner } from "./types";

/** The order in which a stronger mark covers a weaker one on the same element. */
const STRENGTH: MarkKind[] = ["problem", "missing", "important", "edited", "new", "done"];

export class Marking {
  private marks = new Map<string, Mark[]>();

  /** The marks on an element, the strongest first. */
  on(id: string): Mark[] {
    return this.marks.get(id) ?? [];
  }

  /** One mark of each kind and owner per element. */
  set(id: string, mark: Mark) {
    const rest = this.on(id).filter((m) => m.kind !== mark.kind || m.owner !== mark.owner);
    this.marks.set(id, [...rest, mark].sort((a, b) => STRENGTH.indexOf(a.kind) - STRENGTH.indexOf(b.kind)));
  }

  /** Take the marks of one owner away: all, those on one element, or one kind on it. Returns the ids they were on. */
  clear(owner: MarkOwner, id?: string, kind?: MarkKind): string[] {
    const from: string[] = [];
    for (const key of id === undefined ? [...this.marks.keys()] : [id]) {
      const had = this.on(key);
      const left = had.filter((m) => m.owner !== owner || (kind !== undefined && m.kind !== kind));
      if (left.length === had.length) continue;
      if (left.length) this.marks.set(key, left);
      else this.marks.delete(key);
      from.push(key);
    }
    return from;
  }
}
