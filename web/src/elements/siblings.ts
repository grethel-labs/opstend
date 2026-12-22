// The children of one element, in the order they stand on the page.

/** Whether one place comes before another; without it the order of entering counts. */
export type Before<Place> = (a: Place, b: Place) => boolean;

export class Siblings<Item extends { place: Place }, Place> {
  private items: Item[] = [];
  private gone = new Set<Item>();
  /** How many of `items` stand in their order; those after it came later. */
  private settled = 0;

  constructor(private before?: Before<Place>) {}

  add(item: Item) {
    this.items.push(item);
  }

  /** Taken out all at once when the order is asked for, so a long list leaves quickly. */
  remove(item: Item) {
    this.gone.add(item);
  }

  get empty() {
    return this.items.length === this.gone.size;
  }

  inOrder(): Item[] {
    if (this.gone.size) this.sweep();
    if (this.settled < this.items.length) this.sort();
    return this.items;
  }

  private sweep() {
    const here = (item: Item) => !this.gone.has(item);
    const settled = this.items.slice(0, this.settled).filter(here);
    this.items = [...settled, ...this.items.slice(this.settled).filter(here)];
    this.settled = settled.length;
    this.gone.clear();
  }

  /** Put each newcomer in its place among those that stand already: a few comparisons for
   * each newcomer, none for the others. */
  private sort() {
    const { before } = this;
    if (before) {
      const old = this.items.slice(0, this.settled);
      const fresh = this.items.slice(this.settled).sort((a, b) => (a.place === b.place ? 0 : before(a.place, b.place) ? -1 : 1));
      const out: Item[] = [];
      let next = 0;
      for (const item of fresh) {
        let [low, high] = [next, old.length];
        while (low < high) {
          const middle = (low + high) >> 1;
          if (before(old[middle].place, item.place)) low = middle + 1;
          else high = middle;
        }
        for (; next < low; next++) out.push(old[next]);
        out.push(item);
      }
      for (; next < old.length; next++) out.push(old[next]);
      this.items = out;
    }
    this.settled = this.items.length;
  }
}
