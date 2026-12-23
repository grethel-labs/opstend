// The question before something that is no job happens. Only a person answers it: Zorec stops here.
import { useState, type ReactNode } from "react";
import { Button, Dialog, type ActionResult } from "../elements";
import { useT } from "../lib";

export type Question = { title: string; say: ReactNode; yes: string; danger?: boolean; run: () => Promise<unknown> };

export function useConfirm(id: string) {
  const t = useT();
  const [question, setQuestion] = useState<Question | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ask = async (next: Question): Promise<ActionResult> => {
    setError(null);
    setQuestion(next);
    return { ok: true, waits: "confirmation" };
  };
  const close = () => setQuestion(null);
  const answer = async (): Promise<ActionResult> => {
    if (!question) return { ok: false, reason: t("That did not work") };
    setBusy(true);
    setError(null);
    try {
      await question.run();
      close();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  };
  const dialog = (
    <Dialog id={id} open={question !== null} onClose={close} name={question?.title ?? t("Confirm")}
      footer={<>
        <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={close} />
        {question && <Button id={`${id}/yes`} name={question.yes} look={question.danger ? "danger" : "primary"} effect="change" by="person" busy={busy} onPress={answer} />}
      </>}>
      {question?.say}
      {error && <div className="banner warn small" role="alert">{error}</div>}
    </Dialog>
  );
  return { ask, dialog };
}
