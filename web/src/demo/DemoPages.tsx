// Pages only the demo has. Everywhere else, and at every other address, this is the app.
import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { api, type Session } from "../api";
import { useRoute } from "../lib";

const PAGES = {
  "/demo/elements": lazy(() => import("./ElementsDemo").then((m) => ({ default: m.ElementsDemo }))),
  "/demo/parts": lazy(() => import("./PartsDemo").then((m) => ({ default: m.PartsDemo }))),
  "/demo/drawings": lazy(() => import("./DrawingsDemo").then((m) => ({ default: m.DrawingsDemo }))),
  "/demo/zorec": lazy(() => import("./ZorecDemo").then((m) => ({ default: m.ZorecDemo }))),
};

export function DemoPages({ children }: { children: ReactNode }) {
  const { path } = useRoute();
  const Page = path in PAGES ? PAGES[path as keyof typeof PAGES] : null;
  const [demo, setDemo] = useState(false);
  useEffect(() => {
    if (Page) api.get<Session>("/api/session").then((session) => setDemo(session.demo), () => undefined);
  }, [Page]);
  return Page && demo ? <Suspense><Page /></Suspense> : children;
}
