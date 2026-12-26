// The root of all elements: owns the register and gives it to the hook.
import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { pauseWhileHidden } from "../look/motion";
import { ONLINE_DEMO } from "../mode";
import type { ElementSpec } from "./types";
import { followLinks } from "./links";
import { AskZorec } from "./AskZorec";
import { PageView, ROOT } from "./view";

declare global {
  interface Window {
    /** Only in the demo and under test. */
    page?: PageView;
  }
}

/** Where an element stands: on which page, in which element. */
const Place = createContext<{ page: PageView; parent: string | null } | null>(null);

export function usePlace() {
  const place = useContext(Place);
  if (!place) throw new Error("an element outside of <Page>");
  return place;
}

export const usePage = (): PageView => usePlace().page;

/** What is in here belongs to the element with this id. */
export function Inside({ of, children }: { of: string; children: ReactNode }) {
  const { page } = usePlace();
  const place = useMemo(() => ({ page, parent: of }), [page, of]);
  return <Place.Provider value={place}>{children}</Place.Provider>;
}

/** While `waiting`, `page.ready()` does not answer: the first data of the page has not come. */
export function useHold(waiting: boolean) {
  const page = usePage();
  useLayoutEffect(() => (waiting ? page.hold() : undefined), [page, waiting]);
}

/** Let code outside reach the page as `window.page`. */
export function expose(page: PageView) {
  window.page = page;
  return () => {
    if (window.page === page) delete window.page;
  };
}

export function Page({ children }: { children: ReactNode }) {
  const [page] = useState(() => new PageView());
  const root = useRef<ElementSpec>({ id: ROOT, kind: "page", name: document.title || "OpsTend" });
  useLayoutEffect(() => page.enter(root.current, null, document.documentElement), [page]);
  useEffect(() => {
    const moved = () => page.moved();
    addEventListener("hashchange", moved);
    const visible = pauseWhileHidden();
    return () => {
      removeEventListener("hashchange", moved);
      visible();
    };
  }, [page]);
  // After the listener above: it takes away the marks of the page a person left.
  useEffect(() => followLinks(page), [page]);
  useLayoutEffect(() => (ONLINE_DEMO || navigator.webdriver ? expose(page) : undefined), [page]);
  const place = useMemo(() => ({ page, parent: ROOT }), [page]);
  return <Place.Provider value={place}>{children}<AskZorec /></Place.Provider>;
}
