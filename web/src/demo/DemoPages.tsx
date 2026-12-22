// Pages only the demo has. Everywhere else, and at every other address, this is the app.
import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { api, type Session } from "../api";
import { useRoute } from "../lib";

const ElementsDemo = lazy(() => import("./ElementsDemo").then((m) => ({ default: m.ElementsDemo })));

export function DemoPages({ children }: { children: ReactNode }) {
  const asked = useRoute().path === "/demo/elements";
  const [demo, setDemo] = useState(false);
  useEffect(() => {
    if (asked) api.get<Session>("/api/session").then((session) => setDemo(session.demo), () => undefined);
  }, [asked]);
  return asked && demo ? <Suspense><ElementsDemo /></Suspense> : children;
}
