import { useState } from "react";
import { api } from "../api";
import { Button, Dialog, Link, List, Section, State } from "../elements";
import { useCan, useData, useT } from "../lib";

type Step = { id: string; title: string; state: "done" | "open" | "failing"; detail: string; link: string };
export type FirstStepsState = { steps: Step[]; done: number; total: number; dismissed: boolean };

/** What a new fleet still needs (see docs/first-fleet.md); the API decides each state. */
export function useFirstSteps() {
  const isAdmin = useCan("admin");
  return useData<FirstStepsState>(isAdmin ? "/api/first-steps" : null, ["tick", "job"]);
}

/** Whether the sheet is offered at the start: per account, kept by the server. */
export const offerSheet = (offer: boolean) => api.put("/api/first-steps", { dismissed: !offer });

/** The steps, each with its state; the whole line leads to where it is done. */
export function FirstSteps({ state }: { state: FirstStepsState }) {
  const t = useT();
  const pill = (s: Step["state"]) =>
    s === "done" ? <State tone="ok">{t("Done")}</State> : s === "failing" ? <State tone="bad">{t("Failing")}</State> : <State tone="plain">{t("To do")}</State>;
  return (
    <Section id="sheet/first-steps" name={t("First steps")} sub={t("Done: {done} of {total}", { done: state.done, total: state.total })} flush data-zorec="first-steps">
      <List id="sheet/steps" name={t("First steps")} items={state.steps} idOf={(s) => s.id} nameOf={(s) => s.title}
        stateOf={(s) => (s.state === "failing" ? "problem" : s.state === "done" ? "ok" : "warning")}>
        {(step) => (
          <Link id={`sheet/steps/${step.id}/open`} name={step.title} to={step.link} data-step={step.id} data-state={step.state}>
            <span className="row between"><span className="title">{step.title}</span>{pill(step.state)}</span>
            {step.detail && <span className="muted small sheet-detail">{step.detail}</span>}
          </Link>
        )}
      </List>
    </Section>
  );
}

/** On Operations: that steps are open, and where they are. */
export function FirstStepsHint() {
  const t = useT();
  const { data } = useFirstSteps();
  if (!data || data.dismissed || data.done === data.total) return null;
  return (
    <div className="banner info" role="note">
      <span>{t("First steps")} · {t("Done: {done} of {total}", { done: data.done, total: data.total })}</span>
      <Link id="ops/first-steps" name={t("Show them on one sheet")} to="/sheet" look="plain" small />
    </div>
  );
}

/** Whether the sheet is offered at the start; asked before it is switched off. */
export function StopOffering({ dismissed, reload }: { dismissed: boolean; reload: () => void }) {
  const t = useT();
  const [asking, setAsking] = useState(false);
  if (dismissed) return <p className="muted small">{t("This sheet is no longer offered at the start. You find it in the navigation under Help.")}</p>;
  const ask = async () => { setAsking(true); return { ok: true, waits: "confirmation" } as const; };
  const stop = async () => { await offerSheet(false); setAsking(false); reload(); return { ok: true } as const; };
  return (
    <>
      <Button id="sheet/stop-offering" name={t("Do not offer at the start again")} look="quiet" effect="change" data-zorec="first-steps-hide" onPress={ask} />
      <Dialog id="sheet/stop" name={t("Do not offer at the start again")} open={asking} onClose={() => setAsking(false)}
        footer={asking && <>
          <Button id="sheet/stop/cancel" name={t("Cancel")} effect="look" onPress={() => setAsking(false)} />
          <Button id="sheet/stop/confirm" name={t("Do not offer it")} look="primary" effect="change" by="person" call="PUT /api/first-steps" onPress={stop} />
        </>}>
        <p>{t("The start page is then Operations. You find this sheet in the navigation under Help.")}</p>
      </Dialog>
    </>
  );
}
