// The rarer actions of one thing, folded away behind "More". The browser's own disclosure, so
// keyboard and screen reader work, and only one is open at a time.
import type { ReactNode } from "react";
import { useT } from "../lib";

export function More({ children }: { children: ReactNode }) {
  const t = useT();
  return (
    <details className="more" name="more">
      <summary>{t("More")}</summary>
      <div className="more-list">{children}</div>
    </details>
  );
}
