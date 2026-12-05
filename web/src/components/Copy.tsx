import { useState } from "react";
import { useT } from "../lib";
import { Icon } from "./Icon";

/** A value to copy, such as a code or a command. `block` keeps its lines (a file's content). */
export function Copy({ value, label, block = false }: { value: string; label: string; block?: boolean }) {
  const t = useT();
  const [done, setDone] = useState(false);
  return (
    <div className="copy">
      <code aria-label={label} data-testid="copy-value" className={block ? "block" : undefined}>{value}</code>
      <button type="button" className="btn small" onClick={() => navigator.clipboard?.writeText(value).then(() => setDone(true), () => undefined)}>
        <Icon name={done ? "check" : "copy"} size={14} />{done ? t("Copied") : t("Copy")}
      </button>
    </div>
  );
}
