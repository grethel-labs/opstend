// What stands where a page has nothing to show yet, or nothing at all.
import type { ReactNode } from "react";
import { useT } from "../lib";

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Loading() {
  const t = useT();
  return <div className="empty" data-testid="loading">{t("Loading …")}</div>;
}
