import { useState } from "react";
import { Button } from "../elements";
import { useT } from "../lib";

/** A value to copy, such as a code or a command. `block` keeps its lines (a file's content). */
export function Copy({ value, label, block = false }: { value: string; label: string; block?: boolean }) {
  const t = useT();
  const [done, setDone] = useState(false);
  return (
    <div className="copy">
      <code aria-label={label} data-testid="copy-value" className={block ? "block" : undefined}>{value}</code>
      <Button id={null} name={done ? t("Copied") : t("Copy")} icon={done ? "check" : "copy"} small effect="look"
        onPress={() => navigator.clipboard?.writeText(value).then(() => setDone(true), () => undefined)} />
    </div>
  );
}
