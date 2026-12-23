// What Zorec is doing while an answer is prepared: up to three short notes. They stand where
// the answer will be typed.
import { useT } from "../../lib";

export interface Step {
  id: string;
  text: string;
  state: "running" | "done" | "failed";
  result?: string;
  /** When it began, as an ISO time. */
  at: string;
}

const SEEN = 3;
const SIGN = { running: "→", done: "✓", failed: "✕" };

export function Notes({ steps }: { steps: Step[] }) {
  const t = useT();
  return (
    <ul className="zorec-notes">
      {steps.length === 0 && <li>{t("thinking …")}</li>}
      {steps.slice(-SEEN).map((step) => (
        <li key={step.id} data-state={step.state}><span aria-hidden="true">{SIGN[step.state]}</span> {step.text}{step.result && <span className="muted"> · {step.result}</span>}</li>
      ))}
    </ul>
  );
}
