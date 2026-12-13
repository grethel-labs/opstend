import { api } from "../api";
import { href, useCan, useData, useT } from "../lib";
import { Icon } from "./Icon";
import { Card, Pill } from "./ui";

type Step = { id: string; title: string; state: "done" | "open" | "failing"; detail: string; link: string };
type FirstStepsState = { steps: Step[]; done: number; total: number; dismissed: boolean };

/** What a new fleet still needs (see docs/first-fleet.md); the API decides each state. */
export function FirstSteps() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<FirstStepsState>(isAdmin ? "/api/first-steps" : null, ["tick", "job"]);
  if (!data || data.dismissed || data.done === data.total) return null;
  async function hide() {
    await api.put("/api/first-steps", { dismissed: true });
    reload();
  }
  return (
    <Card
      title={<span className="row"><Icon name="check" />{t("First steps")}</span>}
      sub={t("Done: {done} of {total}", { done: data.done, total: data.total })}
      action={<button className="btn small ghost" onClick={hide} data-zorec="first-steps-hide">{t("Hide")}</button>}
      flush
    >
      <div data-zorec="first-steps">
        {data.steps.map((step) => (
          <a key={step.id} className={`item${step.state === "failing" ? " sev-stripe high" : ""}`} href={href(step.link)} style={{ color: "inherit" }} data-step={step.id} data-state={step.state}>
            <div className="row between">
              <span className="title">{step.title}</span>
              {step.state === "done" ? <Pill state="succeeded" /> : step.state === "failing" ? <Pill state="critical" /> : <span className="pill plain">{t("To do")}</span>}
            </div>
            {step.detail && <div className="muted small">{step.detail}</div>}
          </a>
        ))}
      </div>
    </Card>
  );
}
