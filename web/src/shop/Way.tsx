// The steps of installing: stations, where one is, and what comes next.
import { useT } from "../lib";
import { Stations } from "../look/drawings";
import "./shop.css";

export function Way({ names, step }: { names: string[]; step: number }) {
  const t = useT();
  return (
    <div className="app-way">
      <Stations done={step} total={names.length} label={names[step]} />
      <p><b aria-current="step">{t("Step {step} of {total}: {name}", { step: step + 1, total: names.length, name: names[step] })}</b>
        {step + 1 < names.length && <span className="muted"> · {t("Then: {name}", { name: names[step + 1] })}</span>}</p>
    </div>
  );
}
