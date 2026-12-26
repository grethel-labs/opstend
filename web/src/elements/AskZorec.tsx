// The confirmation before a call of Zorec that only asks or tests (elements/asking.ts).
// Only a person answers it: Zorec stops here.
import { useState, useSyncExternalStore } from "react";
import { useT } from "../lib";
import { Button } from "./controls/Button";
import { usePage } from "./Page";
import { Dialog } from "./parts/Dialog";

export function AskZorec() {
  const t = useT();
  const page = usePage();
  const question = useSyncExternalStore(page.watch, () => page.question);
  const [busy, setBusy] = useState(false);
  const answer = async (yes: boolean) => {
    setBusy(true);
    const result = await page.answer(yes);
    setBusy(false);
    return result;
  };
  return (
    <Dialog id="asking" name={t("Zorec asks")} title={question?.name} open={question !== null} onClose={() => void answer(false)}
      footer={<>
        {question && <Button id="asking/cancel" name={t("Cancel")} effect="look" onPress={() => answer(false)} />}
        {question && <Button id="asking/yes" name={t("Yes, do it")} look="primary" effect="change" by="person" busy={busy} onPress={() => answer(true)} />}
      </>}>
      <p>{question?.sentence}</p>
      <p className="small muted">{t("It only asks or tests and changes nothing that lasts.")}</p>
    </Dialog>
  );
}
