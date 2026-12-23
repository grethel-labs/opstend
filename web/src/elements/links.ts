// A link to one element: `…&el=config/access/username` opens the page, scrolls to the element
// and marks it (docs/design-element-system.md, "Marks" and "What people get").
import type { PageView } from "./view";

/** How long the element may take to appear after the address: its data may still be loading. */
const PATIENCE = 8000;

/** The element the address points at, or null. */
export const linkedElement = (hash: string): string | null => new URLSearchParams(hash.split("?")[1] ?? "").get("el");

/** Follow the links of the addresses this page is shown under. Returns how to stop. */
export function followLinks(page: PageView): () => void {
  let turn = 0;
  let marked: string | null = null;
  const follow = async () => {
    const mine = ++turn;
    if (marked) page.clear("guide", marked, "important");
    marked = null;
    const id = linkedElement(location.hash);
    if (!id) return;
    for (const end = performance.now() + PATIENCE; mine === turn && performance.now() < end; ) {
      // Scroll once the page stands still, so that nothing moves the element away again.
      if (page.find(id)) {
        await page.ready().catch(() => {});
        if (mine === turn && page.reveal(id)) marked = id;
        if (marked) return;
      }
      await new Promise((next) => setTimeout(next, 100));
    }
  };
  addEventListener("hashchange", follow);
  void follow();
  return () => {
    turn++;
    removeEventListener("hashchange", follow);
  };
}
