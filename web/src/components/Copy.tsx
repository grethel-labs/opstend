import { useState } from "react";
import { useT } from "../lib";
import { Icon } from "./Icon";

/** A value to copy, such as a code or a command. */
export function Copy({ value, label }: { value: string; label: string }) {
  const t = useT();
  const [done, setDone] = useState(false);
  return (
    <div className="copy">
      <code aria-label={label} data-testid="copy-value">{value}</code>
      <button type="button" className="btn small" onClick={() => navigator.clipboard?.writeText(value).then(() => setDone(true), () => undefined)}>
        <Icon name={done ? "check" : "copy"} size={14} />{done ? t("Copied") : t("Copy")}
      </button>
    </div>
  );
}
